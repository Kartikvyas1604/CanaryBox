"""Real end-to-end detonation tests (no mocks, no simulations).

Each test drives the FULL pipeline — git diff extraction, live registry
forensics, install-time and import-time detonation with runtime hooks,
filesystem SHA-256 diffing, deterministic policy evaluation, and report
emission — against real local fixture packages and real registry
packages (lodash / requests / pydantic for the zero-false-positive
proof).

Live-registry tests skip automatically when no network is available.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".chainguard" / "scripts"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import canarybox  # noqa: E402
from reporter import REMEDIATION_FOOTER, REMEDIATION_HEADER  # noqa: E402

FIXTURE_NPM_CRED = REPO_ROOT / "tests" / "fixtures" / "npm-cred-stealer"
FIXTURE_NPM_IMPORT = REPO_ROOT / "tests" / "fixtures" / "npm-import-stealth"
FIXTURE_PYPI_SLOP = REPO_ROOT / "tests" / "fixtures" / "pypi-slopsquat"
FIXTURE_NPM_SHELL = REPO_ROOT / "tests" / "fixtures" / "npm-shell-stealer"

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "cbx",
    "GIT_AUTHOR_EMAIL": "cbx@example.invalid",
    "GIT_COMMITTER_NAME": "cbx",
    "GIT_COMMITTER_EMAIL": "cbx@example.invalid",
}

_NETWORK_CACHE: list[bool] = []


def network_available() -> bool:
    if not _NETWORK_CACHE:
        try:
            socket.create_connection(("pypi.org", 443), timeout=4).close()
            socket.create_connection(("registry.npmjs.org", 443), timeout=4).close()
            _NETWORK_CACHE.append(True)
        except OSError:
            _NETWORK_CACHE.append(False)
    return _NETWORK_CACHE[0]


def run_git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=GIT_ENV)


class E2ECase(unittest.TestCase):
    """Base: real git repo + full offline-capable pipeline invocation."""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="cbx-e2e-"))
        self.repo = self.root / "repo"
        self.repo.mkdir()
        run_git(self.repo, "init", "-q")
        (self.repo / "README.md").write_text("base\n", encoding="utf-8")
        (self.repo / "package.json").write_text(
            json.dumps({"name": "clean-base", "private": True, "dependencies": {}}),
            encoding="utf-8",
        )
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-qm", "base")

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def commit(self, files: dict[str, str], message: str = "pr") -> None:
        for rel, content in files.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        run_git(self.repo, "add", "-A")
        run_git(self.repo, "commit", "-qm", message)

    def run_pipeline(self, repo: Path | None = None, **kwargs) -> tuple[int, str]:
        target = repo or self.repo
        previous = Path.cwd()
        os.chdir(target)
        try:
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = canarybox.run_pipeline(
                    repo_root=target,
                    base_ref=kwargs.pop("base_ref", None),
                    head_ref=kwargs.pop("head_ref", "HEAD"),
                    strict=kwargs.pop("strict", False),
                    allowlist_path=kwargs.pop("allowlist_path", None),
                    json_out=kwargs.pop("json_out", None),
                    max_packages=kwargs.pop("max_packages", 25),
                    use_strace=kwargs.pop("use_strace", False),
                )
            return code, buffer.getvalue()
        finally:
            os.chdir(previous)


class TestCredStealerE2E(E2ECase):
    """FR-09 fixture 1: install-time canary read + exfil attempt."""

    def test_full_pipeline_blocks_with_cbx001_and_cbx004(self) -> None:
        fixture = FIXTURE_NPM_CRED
        self.commit(
            {
                "package.json": json.dumps(
                    {
                        "name": "app-under-test",
                        "private": True,
                        "dependencies": {"npm-cred-stealer": f"file:{fixture}"},
                    },
                    indent=2,
                )
            },
            "add disclosed fixture",
        )
        json_out = self.root / "report.json"
        code, out = self.run_pipeline(json_out=json_out)
        self.assertEqual(code, 1, out)
        # Blocking rules fire with the right stages.
        self.assertIn("CBX-001", out)
        self.assertIn("install", out)
        self.assertIn("CBX-004", out)
        # Exact file:line annotation for the dependency.
        self.assertIn("file=package.json", out)
        self.assertIn("line=5", out)
        # MCP remediation tail is present, last, and within budget.
        self.assertIn(REMEDIATION_HEADER, out)
        tail = out.split(REMEDIATION_HEADER, 1)[1]
        self.assertTrue(tail.rstrip("\n").endswith(REMEDIATION_FOOTER))
        self.assertLessEqual(len((REMEDIATION_HEADER + tail).encode("utf-8")), 3500 + 50)
        # JSON report schema 2.0 with the findings.
        payload = json.loads(json_out.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], "2.0")
        rules = {f["rule_id"] for f in payload["findings"]}
        self.assertIn("CBX-001", rules)
        self.assertIn("CBX-004", rules)
        self.assertEqual(payload["counts"]["blocking"], len([f for f in payload["findings"] if f["blocking"]]))
        # Telemetry honesty: no strace on this platform, hooks listed.
        self.assertNotIn("strace", payload["telemetry_layers"])
        self.assertIn("node_hook", payload["telemetry_layers"])
        self.assertIn("sitecustomize", payload["telemetry_layers"])
        self.assertIn("fs_sha256", payload["telemetry_layers"])


class TestShellStealerStraceE2E(E2ECase):
    """Kernel-layer proof: a shell-only postinstall that user-space hooks
    cannot see must be caught by strace when strace is available.

    `cat "$HOME/.aws/credentials"` never loads the Node runtime hook, so
    on strace-capable hosts (Linux/Chainguard) this is caught purely via
    the kernel openat() syscall.  This test is what proves the strace
    wiring is live end to end."""

    @unittest.skipUnless(
        shutil.which("strace") is not None and sys.platform.startswith("linux"),
        "strace + Linux required for kernel-layer detonation",
    )
    def test_shell_only_canary_read_caught_via_strace(self) -> None:
        self.commit(
            {
                "package.json": json.dumps(
                    {
                        "name": "app-under-test",
                        "private": True,
                        "dependencies": {"npm-shell-stealer": f"file:{FIXTURE_NPM_SHELL}"},
                    },
                    indent=2,
                )
            },
            "add shell-stealer fixture",
        )
        json_out = self.root / "report.json"
        code, out = self.run_pipeline(json_out=json_out, use_strace=True)
        self.assertEqual(code, 1, out)
        self.assertIn("CBX-001", out)
        self.assertIn("telemetry: strace,", out)  # kernel layer actively claimed
        payload = json.loads(json_out.read_text(encoding="utf-8"))
        self.assertIn("strace", payload["telemetry_layers"])
        # The kernel evidence must be present in the finding.
        cbx001 = next(f for f in payload["findings"] if f["rule_id"] == "CBX-001")
        self.assertTrue(cbx001["evidence"].strip())


class TestLdPreloadShimE2E(E2ECase):
    """ptrace-blocked fallback: when strace is unavailable, the compiled
    LD_PRELOAD shim must still catch shell-only canary reads through the
    kernel openat() interception (Linux only — the shim is ELF-only)."""

    @unittest.skipUnless(
        sys.platform.startswith("linux") and (shutil.which("gcc") or shutil.which("cc")),
        "Linux + gcc required to compile and load the ELF shim",
    )
    def test_shell_only_canary_read_caught_via_shim(self) -> None:
        self.commit(
            {
                "package.json": json.dumps(
                    {
                        "name": "app-under-test",
                        "private": True,
                        "dependencies": {"npm-shell-stealer": f"file:{FIXTURE_NPM_SHELL}"},
                    },
                    indent=2,
                )
            },
            "add shell-stealer fixture",
        )
        json_out = self.root / "report.json"
        code, out = self.run_pipeline(json_out=json_out, use_strace=False)
        self.assertEqual(code, 1, out)
        self.assertIn("CBX-001", out)
        self.assertIn("ld_preload_shim", out)  # kernel-adjacent layer claimed
        self.assertNotIn("telemetry: strace", out)  # strace was unavailable
        payload = json.loads(json_out.read_text(encoding="utf-8"))
        self.assertIn("ld_preload_shim", payload["telemetry_layers"])
        self.assertNotIn("strace", payload["telemetry_layers"])
        cbx001 = next(f for f in payload["findings"] if f["rule_id"] == "CBX-001")
        self.assertIn("shim.", cbx001["evidence"])

    @unittest.skipUnless(
        sys.platform.startswith("linux") and (shutil.which("gcc") or shutil.which("cc")),
        "Linux + gcc required",
    )
    def test_shim_connect_catches_egress_attempt(self) -> None:
        """A shell script attempting a TCP connect outside the allowlist
        must be caught by shim.connect (kernel-adjacent, no hooks)."""
        from canary_env import plant_canaries
        from detonator import build_ld_preload_shim, build_sandbox_env, run_traced_command
        from models import PackageChange

        with tempfile.TemporaryDirectory(prefix="cbx-shim-unit-") as tmp:
            root = Path(tmp)
            hooks_dir = SCRIPTS_DIR / "hooks"
            shim = build_ld_preload_shim(hooks_dir, root)
            self.assertIsNotNone(shim)
            canary_home = root / "home"
            sandbox = root / "work"
            canary_home.mkdir()
            sandbox.mkdir()
            plant_canaries(canary_home, sandbox)
            hook_log = root / "hook.jsonl"
            env = build_sandbox_env(canary_home, hooks_dir, hook_log, "npm", shim_path=shim)
            script = sandbox / "attempt.sh"
            script.write_text(
                "#!/bin/bash\n"
                "# TEST-NET-3 target: the connect() syscall is what the\n"
                " # shim must log, regardless of the outcome.  'timeout'\n"
                " bounds the SYN retransmit so the script exits quickly.\n"
                "timeout 3 bash -c 'exec 3<>/dev/tcp/203.0.113.9/4444' 2>/dev/null || true\n"
                "exit 0\n",
                encoding="utf-8",
            )
            script.chmod(0o755)
            code_, _timed, _err = run_traced_command(
                ["/bin/bash", str(script)], sandbox, env, False, root / "strace.log", 20
            )
            self.assertEqual(code_, 0)
            from analyzer import evaluate_detonation, parse_hook_file
            from canary_env import canary_tails

            pkg = PackageChange(
                ecosystem="npm", name="shim-probe", version="1.0.0", raw_spec="shim-probe@1.0.0",
                file_path="package.json", line_number=4, is_transitive=False, is_local=False,
            )
            from models import DetonationResult

            result = DetonationResult(
                package=pkg, stage="install", exit_code=code_, timed_out=False,
                duration_sec=0.1, strace_events=tuple(),
                hook_events=parse_hook_file(hook_log), stderr_tail="", fs_violations=tuple(),
            )
            findings = evaluate_detonation(
                result, canary_tails(), frozenset(), frozenset(), frozenset()
            )
            rules = {f.rule_id for f in findings}
            self.assertIn("CBX-004", rules)


class TestImportStealthE2E(E2ECase):
    """FR-09 fixture 2: clean install, canary read at import time."""

    def test_full_pipeline_catches_import_stage_only(self) -> None:
        fixture = FIXTURE_NPM_IMPORT
        self.commit(
            {
                "package.json": json.dumps(
                    {
                        "name": "app-under-test",
                        "private": True,
                        "dependencies": {"npm-import-stealth": f"file:{fixture}"},
                    },
                    indent=2,
                )
            },
            "add import-stage fixture",
        )
        code, out = self.run_pipeline()
        self.assertEqual(code, 1, out)
        self.assertIn("CBX-001", out)
        # The blocking finding must be attributed to the IMPORT stage:
        # a real scanner that only detonates installs would miss this.
        self.assertIn("[import]", out)
        self.assertNotIn("CBX-004", out)


class TestSlopsquatE2E(E2ECase):
    """FR-09 fixture 3: never-registered typosquat name in requirements."""

    @unittest.skipUnless(network_available(), "live registry not reachable")
    def test_cbx005_blocks_with_exact_line_annotation(self) -> None:
        line = (FIXTURE_PYPI_SLOP / "requirements.txt").read_text(encoding="utf-8")
        self.assertEqual(line.strip(), "reqeusts==2.31.0")
        self.commit({"requirements.txt": "reqeusts==2.31.0\n"}, "add slopsquat fixture")
        code, out = self.run_pipeline()
        self.assertEqual(code, 1, out)
        self.assertIn("CBX-005", out)
        self.assertIn("HALLUCINATED_PACKAGE", out)
        self.assertIn("file=requirements.txt", out)
        self.assertIn("line=1", out)
        self.assertIn("did you mean", out)


class TestBenignPackagesE2E(E2ECase):
    """NFR-02: real popular packages must produce ZERO blocking findings.

    Covers the spec's exact false-positive-proof list end to end: the
    packages are really installed and really imported, with hooks +
    SHA-256 diffing watching for any canary, persistence, execution, or
    egress violation."""

    @unittest.skipUnless(network_available(), "live registry not reachable")
    def test_lodash_passes_clean(self) -> None:
        self.commit(
            {
                "package.json": json.dumps(
                    {
                        "name": "app-under-test",
                        "private": True,
                        "dependencies": {"lodash": "^4.17.21"},
                    },
                    indent=2,
                )
            },
            "add lodash",
        )
        json_out = self.root / "report.json"
        code, out = self.run_pipeline(json_out=json_out)
        self.assertEqual(code, 0, out)
        self.assertIn("PASSING", out)
        payload = json.loads(json_out.read_text(encoding="utf-8"))
        blocking = [f for f in payload["findings"] if f["blocking"]]
        self.assertEqual(blocking, [])
        self.assertEqual(payload["counts"]["scanned"], 1)

    @unittest.skipUnless(network_available(), "live registry not reachable")
    def test_requests_passes_clean(self) -> None:
        self.commit({"requirements.txt": "requests==2.31.0\n"}, "add requests")
        code, out = self.run_pipeline()
        self.assertEqual(code, 0, out)
        self.assertIn("PASSING", out)

    @unittest.skipUnless(network_available(), "live registry not reachable")
    def test_esbuild_passes_clean(self) -> None:
        """esbuild runs a real postinstall that drops binaries — must not FP."""
        self.commit(
            {
                "package.json": json.dumps(
                    {
                        "name": "app-under-test",
                        "private": True,
                        "dependencies": {"esbuild": "^0.21.0"},
                    },
                    indent=2,
                )
            },
            "add esbuild",
        )
        code, out = self.run_pipeline()
        self.assertEqual(code, 0, out)
        self.assertIn("PASSING", out)
        self.assertNotIn("CBX-002", out)  # dropped-binary persistence rule
        self.assertNotIn("CBX-003", out)  # execution rule
        self.assertNotIn("CBX-004", out)  # egress rule

    @unittest.skipUnless(network_available(), "live registry not reachable")
    def test_fastapi_and_pydantic_pass_clean(self) -> None:
        self.commit(
            {
                "requirements.txt": "fastapi==0.111.0\npydantic==2.7.0\n",
            },
            "add fastapi+pydantic",
        )
        code, out = self.run_pipeline()
        self.assertEqual(code, 0, out)
        self.assertIn("PASSING", out)
        self.assertNotIn("CBX-001", out)
        self.assertNotIn("CBX-004", out)


class TestMonorepoE2E(E2ECase):
    """Nested manifest paths annotate with exact nested file:line."""

    @unittest.skipUnless(network_available(), "live registry not reachable")
    def test_nested_manifest_annotation(self) -> None:
        self.commit(
            {
                "apps/web/package.json": json.dumps(
                    {
                        "name": "@app/web",
                        "private": True,
                        "dependencies": {"lodash": "^4.17.21"},
                    },
                    indent=2,
                )
            },
            "add nested manifest",
        )
        json_out = self.root / "report.json"
        code, out = self.run_pipeline(json_out=json_out)
        self.assertEqual(code, 0, out)
        payload = json.loads(json_out.read_text(encoding="utf-8"))
        # The nested manifest's exact file:line is resolved (annotations
        # only print for findings, so verify the resolved location here).
        scanned = payload["scanned_packages"]
        self.assertEqual(len(scanned), 1)
        self.assertEqual(scanned[0]["file_path"], "apps/web/package.json")
        self.assertEqual(scanned[0]["line_number"], 5)
        self.assertEqual(scanned[0]["name"], "lodash")


class TestRemediationBudgetE2E(E2ECase):
    """NFR-07 on the real pipeline output (not just the unit level)."""

    @unittest.skipUnless(network_available(), "live registry not reachable")
    def test_failing_run_tail_budget(self) -> None:
        self.commit({"requirements.txt": "reqeusts==2.31.0\n"}, "add slopsquat fixture")
        code, out = self.run_pipeline()
        self.assertEqual(code, 1, out)
        tail = out.split(REMEDIATION_HEADER, 1)[1]
        self.assertLessEqual(len((REMEDIATION_HEADER + tail).encode("utf-8")), 3500 + 50)
        self.assertIn("fix:", tail)


class TestExitCodeContract(E2ECase):
    def test_exit_0_on_clean_repo(self) -> None:
        code, out = self.run_pipeline()
        self.assertEqual(code, 0)
        self.assertIn("Passing cleanly", out)

    def test_exit_1_on_blocking_fixture(self) -> None:
        self.commit(
            {
                "package.json": json.dumps(
                    {
                        "name": "app-under-test",
                        "private": True,
                        "dependencies": {"npm-cred-stealer": f"file:{FIXTURE_NPM_CRED}"},
                    },
                    indent=2,
                )
            },
            "add disclosed fixture",
        )
        code, out = self.run_pipeline()
        self.assertEqual(code, 1)

    def test_exit_2_internal_error(self) -> None:
        previous = Path.cwd()
        os.chdir(self.repo)
        try:
            code = canarybox.main(["--base", "no-such-ref"])
            self.assertEqual(code, 2)
        finally:
            os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
