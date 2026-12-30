"""Unit tests for the reporter: PR annotations, MCP remediation byte
budget (NFR-07), JSON schema 2.0 payload, and emit_report exit codes."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".chainguard" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from reporter import (  # noqa: E402
    REMEDIATION_FOOTER,
    REMEDIATION_HEADER,
    build_report_payload,
    emit_report,
    format_mcp_remediation_block,
    format_pr_annotation,
    write_json_report,
)
from models import Finding, PackageChange  # noqa: E402


def pkg(name: str = "reqeusts", line: int = 12, path: str = "requirements.txt") -> PackageChange:
    return PackageChange(
        ecosystem="pypi",
        name=name,
        version="==2.31.0",
        raw_spec=f"{name}==2.31.0",
        file_path=path,
        line_number=line,
        is_transitive=False,
        is_local=False,
    )


def finding(
    rule_id: str = "CBX-005",
    severity: str = "CRITICAL",
    blocking: bool = True,
    name: str = "reqeusts",
    line: int = 12,
    stage: str = "registry",
    summary: str = "HALLUCINATED_PACKAGE: 'reqeusts' is not registered on pypi.org.",
    evidence: str = "HTTPS GET pypi.org returned 404 for 'reqeusts'.",
    remediation: str = "Remove 'reqeusts' from requirements.txt:12 or correct the spelling.",
    telemetry: tuple[str, ...] = (),
) -> Finding:
    return Finding(
        rule_id=rule_id,
        severity=severity,  # type: ignore[arg-type]
        blocking=blocking,
        package=pkg(name, line),
        stage=stage,  # type: ignore[arg-type]
        summary=summary,
        evidence=evidence,
        remediation=remediation,
        telemetry=telemetry,
    )


class TestFormatPrAnnotation(unittest.TestCase):
    def test_critical_annotation_shape(self) -> None:
        line = format_pr_annotation(finding())
        self.assertTrue(line.startswith("::error "))
        self.assertIn("file=requirements.txt", line)
        self.assertIn("line=12", line)
        self.assertIn("title=CanaryBox CBX-005 [registry] reqeusts::", line)
        self.assertIn("HALLUCINATED_PACKAGE", line)

    def test_warning_annotation_level(self) -> None:
        line = format_pr_annotation(finding(rule_id="CBX-006", severity="WARNING", blocking=False))
        self.assertTrue(line.startswith("::warning "))
        self.assertIn("line=12", line)

    def test_annotation_is_single_line(self) -> None:
        multi = finding(
            summary="line one\nline two\n\tweird indent",
            evidence="ev\nline",
            remediation="fix\nline",
        )
        line = format_pr_annotation(multi)
        self.assertNotIn("\n", line)

    def test_annotation_bounded(self) -> None:
        huge = finding(
            summary="S" * 5000,
            evidence="E" * 5000,
            remediation="R" * 5000,
        )
        line = format_pr_annotation(huge)
        self.assertLessEqual(len(line.encode("utf-8")), 1024)


class TestMcpRemediationBlock(unittest.TestCase):
    LAYERS = ["strace", "node_hook", "sitecustomize", "fs_sha256"]

    def test_small_input_full_fidelity(self) -> None:
        block = format_mcp_remediation_block([finding()], self.LAYERS)
        self.assertTrue(block.startswith(REMEDIATION_HEADER))
        self.assertTrue(block.endswith(REMEDIATION_FOOTER))
        self.assertIn("telemetry: strace, node_hook, sitecustomize, fs_sha256", block)
        self.assertIn("blockers:", block)
        self.assertIn("- CBX-005 CRITICAL registry reqeusts requirements.txt:12", block)
        self.assertIn("evidence:", block)
        self.assertIn("fix:", block)

    def test_budget_under_many_findings(self) -> None:
        findings = []
        for index in range(25):
            findings.append(
                finding(
                    name=f"pkg-{index}",
                    line=index + 1,
                    summary=f"HALLUCINATED_PACKAGE: 'pkg-{index}' is not registered.",
                )
            )
        block = format_mcp_remediation_block(findings, self.LAYERS)
        self.assertLessEqual(len(block.encode("utf-8")), 3500)
        self.assertTrue(block.startswith(REMEDIATION_HEADER))
        self.assertTrue(block.endswith(REMEDIATION_FOOTER))
        # 25 one-liner blockers fit comfortably; all must be listed.
        for index in range(25):
            self.assertIn(f"pkg-{index}", block)

    def test_extreme_evidence_sizes_stay_in_budget(self) -> None:
        findings = [
            finding(
                name=f"pkg-{i}",
                evidence="E" * 3000,
                remediation="R" * 3000,
                line=i + 1,
            )
            for i in range(10)
        ]
        block = format_mcp_remediation_block(findings, self.LAYERS)
        self.assertLessEqual(len(block.encode("utf-8")), 3500)

    def test_pathological_long_names_stay_in_budget(self) -> None:
        findings = [finding(name="p" * 2000, line=i + 1) for i in range(10)]
        block = format_mcp_remediation_block(findings, self.LAYERS)
        self.assertLessEqual(len(block.encode("utf-8")), 3500)

    def test_determinism(self) -> None:
        findings = [finding(), finding(rule_id="CBX-006", severity="WARNING", blocking=False)]
        one = format_mcp_remediation_block(findings, self.LAYERS)
        two = format_mcp_remediation_block(findings, self.LAYERS)
        self.assertEqual(one, two)

    def test_nfr07_exact_spec_case(self) -> None:
        """The canonical NFR-07 assertion from the spec."""
        findings = [
            finding(),
            finding(
                rule_id="CBX-004",
                severity="HIGH",
                name="suspicious-pkg",
                evidence="connect(203.0.113.9:443) = -1 EACCES (egress-blocked)",
            ),
        ]
        block = format_mcp_remediation_block(findings, self.LAYERS)
        self.assertLessEqual(len(block.encode("utf-8")), 3500)

    def test_empty_layers(self) -> None:
        block = format_mcp_remediation_block([finding()], [])
        self.assertIn("telemetry: none-active", block)


class TestBuildReportPayload(unittest.TestCase):
    def test_schema_20(self) -> None:
        payload = build_report_payload(
            [finding()],
            [pkg()],
            ["node_hook", "fs_sha256"],
            duration_sec=12.3456,
        )
        self.assertEqual(payload["schema_version"], "2.0")
        self.assertEqual(payload["tool"], "CanaryBox")
        self.assertIn("generated_at", payload)
        self.assertEqual(payload["duration_sec"], 12.346)
        self.assertEqual(payload["counts"], {"scanned": 1, "findings": 1, "blocking": 1, "warnings": 0})
        self.assertEqual(payload["scanned_packages"][0]["name"], "reqeusts")
        self.assertEqual(payload["findings"][0]["rule_id"], "CBX-005")

    def test_findings_sorted_deterministically(self) -> None:
        f1 = finding(line=5)
        f2 = finding(rule_id="CBX-004", severity="HIGH", name="other", line=3)
        payload = build_report_payload([f1, f2], [pkg(), pkg("other", 3)], [])
        self.assertEqual(payload["findings"][0]["package"]["name"], "other")
        self.assertEqual(payload["findings"][1]["package"]["name"], "reqeusts")


class TestWriteJsonReport(unittest.TestCase):
    def test_writes_valid_json(self) -> None:
        handle = tempfile.NamedTemporaryFile("r", suffix=".json", delete=False)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        payload = build_report_payload([finding()], [pkg()], ["fs_sha256"])
        write_json_report(Path(handle.name), payload)
        data = json.loads(Path(handle.name).read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], "2.0")

    def test_creates_parent_dirs(self) -> None:
        base = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(base, ignore_errors=True))
        target = Path(base) / "deep" / "nested" / "report.json"
        write_json_report(target, {"schema_version": "2.0"})
        self.assertTrue(target.is_file())


class TestEmitReport(unittest.TestCase):
    def _run(self, findings, scanned, layers, json_out=None) -> tuple[int, str]:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = emit_report(findings, scanned, layers, json_out)
        return code, buffer.getvalue()

    def test_exit_0_no_findings(self) -> None:
        code, out = self._run([], [], ["fs_sha256"])
        self.assertEqual(code, 0)
        self.assertIn(
            "CanaryBox: No newly added or updated npm/PyPI dependencies detected. "
            "Passing cleanly.",
            out,
        )

    def test_exit_0_scanned_but_clean(self) -> None:
        code, out = self._run([], [pkg()], ["fs_sha256"])
        self.assertEqual(code, 0)
        self.assertIn("PASSING", out)

    def test_exit_1_blocking(self) -> None:
        code, out = self._run([finding()], [pkg()], ["fs_sha256"])
        self.assertEqual(code, 1)
        self.assertIn("BLOCKING", out)
        # The remediation block must be the LAST stdout bytes.
        tail = out.rstrip("\n")
        self.assertTrue(tail.endswith(REMEDIATION_FOOTER))
        self.assertLessEqual(len(tail.split(REMEDIATION_HEADER)[-1].encode("utf-8")) + len(REMEDIATION_HEADER), 3500 + 50)

    def test_exit_0_warnings_only(self) -> None:
        code, out = self._run(
            [finding(rule_id="CBX-006", severity="WARNING", blocking=False)], [pkg()], []
        )
        self.assertEqual(code, 0)
        self.assertIn("PASSING", out)
        self.assertIn("::warning", out)

    def test_json_out_written_on_pass(self) -> None:
        handle = tempfile.NamedTemporaryFile("r", suffix=".json", delete=False)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        code, _ = self._run([], [], ["fs_sha256"], json_out=Path(handle.name))
        self.assertEqual(code, 0)
        data = json.loads(Path(handle.name).read_text(encoding="utf-8"))
        self.assertEqual(data["counts"]["scanned"], 0)


def _emit_with_stdout(findings, scanned, layers, json_out=None) -> tuple[int, str]:
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code = emit_report(findings, scanned, layers, json_out)
    return code, buffer.getvalue()


class TestStepSummary(unittest.TestCase):
    def _run_with_summary_env(self, findings, scanned) -> tuple[int, str]:
        with tempfile.TemporaryDirectory(prefix="cbx-summary-") as tmp:
            summary = Path(tmp) / "summary.md"
            previous = os.environ.get("GITHUB_STEP_SUMMARY")
            os.environ["GITHUB_STEP_SUMMARY"] = str(summary)
            try:
                code, _ = _emit_with_stdout(findings, scanned, ["fs_sha256"])
            finally:
                if previous is None:
                    os.environ.pop("GITHUB_STEP_SUMMARY", None)
                else:
                    os.environ["GITHUB_STEP_SUMMARY"] = previous
            return code, summary.read_text(encoding="utf-8") if summary.exists() else ""

    def test_summary_written_on_block(self) -> None:
        code, summary = self._run_with_summary_env([finding()], [pkg()])
        self.assertEqual(code, 1)
        self.assertIn("## CanaryBox Supply-Chain Report", summary)
        self.assertIn("| CBX-005 | CRITICAL | registry | reqeusts | `requirements.txt:12` |", summary)
        self.assertIn("**Result: ❌ BLOCKED**", summary)

    def test_summary_written_on_pass(self) -> None:
        code, summary = self._run_with_summary_env([], [pkg()])
        self.assertEqual(code, 0)
        self.assertIn("**Result: ✅ PASS**", summary)
        self.assertIn("0 blocking, 0 advisory", summary)

    def test_summary_skipped_without_env(self) -> None:
        previous = os.environ.pop("GITHUB_STEP_SUMMARY", None)
        try:
            code, out = _emit_with_stdout([finding()], [pkg()], ["fs_sha256"])
            self.assertEqual(code, 1)
        finally:
            if previous is not None:
                os.environ["GITHUB_STEP_SUMMARY"] = previous


if __name__ == "__main__":
    unittest.main()
