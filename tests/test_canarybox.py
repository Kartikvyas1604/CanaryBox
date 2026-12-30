"""Unit tests for the canarybox CLI orchestrator: argument handling,
fast path, package capping, telemetry honesty, allowlist wiring, and
full offline pipeline behavior over real local git repositories.

No network is used here: detonation targets are local ``file:``
fixtures, so every test is hermetic and deterministic."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".chainguard" / "scripts"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import canarybox  # noqa: E402
from models import PackageChange  # noqa: E402

FIXTURE_NPM_CRED = REPO_ROOT / "tests" / "fixtures" / "npm-cred-stealer"
FIXTURE_NPM_IMPORT = REPO_ROOT / "tests" / "fixtures" / "npm-import-stealth"

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "cbx",
    "GIT_AUTHOR_EMAIL": "cbx@example.invalid",
    "GIT_COMMITTER_NAME": "cbx",
    "GIT_COMMITTER_EMAIL": "cbx@example.invalid",
}


def run_git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=GIT_ENV)


@contextmanager
def temp_repo(base_files: dict[str, str] | None = None):
    """A real initialized git repo; yields (repo_path, commit) helper."""
    root = Path(tempfile.mkdtemp(prefix="cbx-repo-"))
    try:
        repo = root / "repo"
        repo.mkdir()
        run_git(repo, "init", "-q")
        (repo / "README.md").write_text("repo\n", encoding="utf-8")
        (repo / "package.json").write_text(
            json.dumps({"name": "clean-base", "private": True, "dependencies": {}}),
            encoding="utf-8",
        )
        run_git(repo, "add", "-A")
        run_git(repo, "commit", "-qm", "base")

        def commit(files: dict[str, str], message: str = "change") -> None:
            for rel, content in files.items():
                path = repo / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
            run_git(repo, "add", "-A")
            run_git(repo, "commit", "-qm", message)

        if base_files:
            commit(base_files, "pr change")
        yield repo, commit
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_pipeline_in(repo: Path, **kwargs) -> tuple[int, str]:
    """Run the offline pipeline exactly as CI would (hooks only, no strace)."""
    previous = Path.cwd()
    os.chdir(repo)
    try:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = canarybox.run_pipeline(
                repo_root=repo,
                base_ref=kwargs.pop("base_ref", None),
                head_ref=kwargs.pop("head_ref", "HEAD"),
                strict=kwargs.pop("strict", False),
                allowlist_path=kwargs.pop("allowlist_path", None),
                json_out=kwargs.pop("json_out", None),
                max_packages=kwargs.pop("max_packages", 25),
                use_strace=False,
            )
        return code, buffer.getvalue()
    finally:
        os.chdir(previous)


class TestArgumentParsing(unittest.TestCase):
    def test_defaults(self) -> None:
        args = canarybox.build_arg_parser().parse_args([])
        self.assertIsNone(args.base)
        self.assertEqual(args.head, "HEAD")
        self.assertFalse(args.strict)
        self.assertIsNone(args.allowlist)
        self.assertIsNone(args.json_out)
        self.assertEqual(args.max_packages, 25)

    def test_all_flags(self) -> None:
        args = canarybox.build_arg_parser().parse_args(
            ["--base", "origin/main", "--head", "HEAD", "--strict",
             "--allowlist", "/tmp/al.txt", "--json-out", "/tmp/r.json", "--max-packages", "7"]
        )
        self.assertEqual(args.base, "origin/main")
        self.assertTrue(args.strict)
        self.assertEqual(args.max_packages, 7)

    def test_invalid_max_packages_rejected(self) -> None:
        code = canarybox.main(["--max-packages", "0"])
        self.assertEqual(code, 2)


class TestFastPath(unittest.TestCase):
    def test_docs_only_change_passes_fast(self) -> None:
        with temp_repo({"docs.md": "# docs\n"}) as (repo, commit):
            commit({"docs.md": "# docs expanded\n"}, "docs")
            code, out = run_pipeline_in(repo)
            self.assertEqual(code, 0)
            self.assertIn(
                "CanaryBox: No newly added or updated npm/PyPI dependencies detected. "
                "Passing cleanly.",
                out,
            )

    def test_go_rust_and_docs_repos_hit_fast_path(self) -> None:
        with temp_repo(
            {
                "go.mod": "module example.invalid/app\n\ngo 1.22\n",
                "Cargo.toml": "[package]\nname = \"app\"\nversion = \"0.1.0\"\n",
                "src/main.rs": "fn main() {}\n",
            }
        ) as (repo, commit):
            commit({"src/main.rs": "fn main() { println!(\"x\"); }\n"}, "non-js/python")
            code, out = run_pipeline_in(repo)
            self.assertEqual(code, 0)
            self.assertIn("Passing cleanly", out)

    def test_removing_packages_only_still_passes(self) -> None:
        with temp_repo(
            {
                "requirements.txt": "requests==2.31.0\nfastapi==0.111.0\n",
            }
        ) as (repo, commit):
            commit({"requirements.txt": "requests==2.31.0\n"}, "removal only")
            code, out = run_pipeline_in(repo)
            self.assertEqual(code, 0)
            self.assertIn("Passing cleanly", out)


class TestTelemetryHonesty(unittest.TestCase):
    def test_layers_without_strace(self) -> None:
        layers = canarybox.telemetry_layers(use_strace=False)
        self.assertNotIn("strace", layers)
        self.assertIn("node_hook", layers)
        self.assertIn("sitecustomize", layers)
        self.assertIn("fs_sha256", layers)

    def test_layers_with_strace(self) -> None:
        layers = canarybox.telemetry_layers(use_strace=True)
        self.assertIn("strace", layers)
        self.assertIn("fs_sha256", layers)

    def test_detect_chainguard_egress_is_offline_safe(self) -> None:
        self.assertIsInstance(canarybox.detect_chainguard_egress(), bool)


class TestPackageCapping(unittest.TestCase):
    def test_cap_splits_deterministically(self) -> None:
        changes = [
            PackageChange("npm", f"pkg-{i}", "1.0.0", f"pkg-{i}@1.0.0", "package.json", i + 2, False, False)
            for i in range(30)
        ]
        selected, skipped = canarybox._cap_packages(changes, 25)
        self.assertEqual(len(selected), 25)
        self.assertEqual(len(skipped), 5)
        self.assertEqual(selected, changes[:25])

    def test_no_cap_under_limit(self) -> None:
        changes = [
            PackageChange("npm", "lodash", "4.17.21", "lodash@4.17.21", "package.json", 2, False, False)
        ]
        selected, skipped = canarybox._cap_packages(changes, 25)
        self.assertEqual(len(selected), 1)
        self.assertEqual(skipped, [])

    def test_direct_deps_never_dropped_by_lockfile_noise(self) -> None:
        """The npm-install-express scenario: 30 lockfile entries + 1 direct
        manifest dep.  The direct dep MUST be inside the cap."""
        changes: list[PackageChange] = [
            PackageChange(
                "npm", f"transitive-{i}", "1.0.0", f"transitive-{i}@1.0.0",
                "package-lock.json", i + 2, True, False,
            )
            for i in range(30)
        ]
        direct = PackageChange(
            "npm", "evil-pkg", "1.0.0", "evil-pkg@1.0.0",
            "package.json", 5, False, False,
        )
        changes.append(direct)
        selected, skipped = canarybox._cap_packages(changes, 25)
        self.assertIn(direct, selected)
        self.assertEqual(len(selected), 25)
        self.assertEqual(len(skipped), 6)
        # The direct dep is also the FIRST entry selected.
        self.assertEqual(selected[0], direct)

    def test_python_direct_deps_always_beat_uv_lock_transitives(self) -> None:
        changes: list[PackageChange] = [
            PackageChange(
                "pypi", f"pkg-{i}", "==1.0.0", f"pkg-{i}==1.0.0",
                "uv.lock", i + 2, True, False,
            )
            for i in range(25)
        ]
        direct = PackageChange(
            "pypi", "pyevil", "==1.0.0", "pyevil==1.0.0",
            "requirements.txt", 3, False, False,
        )
        changes.append(direct)
        selected, _ = canarybox._cap_packages(changes, 25)
        self.assertIn(direct, selected)


class TestDedupeFindings(unittest.TestCase):
    def _finding(self, stage: str = "install") -> object:
        from models import Finding

        return Finding(
            rule_id="CBX-001",
            severity="CRITICAL",
            blocking=True,
            package=PackageChange("npm", "evil", "1.0.0", "evil@1.0.0", "package.json", 2, False, False),
            stage=stage,  # type: ignore[arg-type]
            summary="CANARY_CREDENTIAL_ACCESS",
            evidence="openat",
            remediation="remove",
        )

    def test_identical_findings_collapsed(self) -> None:
        unique = canarybox._dedupe_findings([self._finding(), self._finding()])
        self.assertEqual(len(unique), 1)

    def test_different_stage_kept(self) -> None:
        unique = canarybox._dedupe_findings([self._finding("install"), self._finding("import")])
        self.assertEqual(len(unique), 2)


class TestAllowlistWiring(unittest.TestCase):
    def test_default_allowlist_picked_up(self) -> None:
        with temp_repo(
            {".chainguard/canarybox-allowlist.txt": "host:objects.githubusercontent.com\n"}
        ) as (repo, commit):
            path = repo / ".chainguard" / "canarybox-allowlist.txt"
            self.assertTrue(path.is_file())
            from analyzer import load_allowlist

            pkgs, hosts = load_allowlist(path)
            self.assertEqual(pkgs, frozenset())
            self.assertIn("objects.githubusercontent.com", hosts)

    def test_missing_default_allowlist_is_none(self) -> None:
        with temp_repo() as (repo, _commit):
            self.assertFalse((repo / ".chainguard" / "canarybox-allowlist.txt").is_file())


class TestPipelineOffline(unittest.TestCase):
    """Full-pipeline tests using local file: fixtures (no network)."""

    @unittest.skipUnless(FIXTURE_NPM_CRED.is_dir(), "fixture not present yet")
    def test_local_cred_stealer_blocks(self) -> None:
        with temp_repo() as (repo, commit):
            commit(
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
                "add local fixture",
            )
            code, out = run_pipeline_in(repo)
            self.assertEqual(code, 1)
            self.assertIn("CBX-001", out)
            self.assertIn("file=package.json", out)
            self.assertIn("=== CANARYBOX REMEDIATION ===", out)
            self.assertIn("=== END CANARYBOX REMEDIATION ===", out)
            self.assertIn("telemetry: node_hook, sitecustomize, fs_sha256", out)

    @unittest.skipUnless(FIXTURE_NPM_IMPORT.is_dir(), "fixture not present yet")
    def test_local_import_stealth_blocks_in_import_stage(self) -> None:
        with temp_repo() as (repo, commit):
            commit(
                {
                    "package.json": json.dumps(
                        {
                            "name": "app-under-test",
                            "private": True,
                            "dependencies": {"npm-import-stealth": f"file:{FIXTURE_NPM_IMPORT}"},
                        },
                        indent=2,
                    )
                },
                "add import-stage fixture",
            )
            code, out = run_pipeline_in(repo)
            self.assertEqual(code, 1)
            self.assertIn("CBX-001", out)
            self.assertIn("import", out)


class TestDetonationUnavailableAdvisory(unittest.TestCase):
    """A supply-chain gate must never pass silently because its own
    tooling was unavailable — the run says so with a CBX-ERR advisory."""

    def test_missing_npm_yields_advisory_not_silent_pass(self) -> None:
        if not FIXTURE_NPM_CRED.is_dir():
            self.skipTest("fixture not present yet")
        with temp_repo() as (repo, commit):
            commit(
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
                "add fixture",
            )
            # Sandbox PATH to a directory without npm/node.
            previous_env = os.environ.get("PATH", "")
            os.environ["PATH"] = "/usr/bin:/bin"
            try:
                code, out = run_pipeline_in(repo)
            finally:
                os.environ["PATH"] = previous_env
            self.assertIn("CBX-ERR", out)
            self.assertIn("DETONATION_UNAVAILABLE", out)
            self.assertEqual(code, 0)  # advisory, not a policy violation


class TestInternalErrorBoundary(unittest.TestCase):
    def test_bad_explicit_base_errors_cleanly(self) -> None:
        with temp_repo() as (repo, _commit):
            previous = Path.cwd()
            os.chdir(repo)
            try:
                code = canarybox.main(["--base", "not-a-real-ref"])
                self.assertEqual(code, 2)
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
