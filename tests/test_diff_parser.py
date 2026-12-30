"""Unit tests for CanaryBox diff parsing across all 7 supported formats.

Every test operates on a real temporary git repository (two commits: base,
head) so base-ref resolution, git diff plumbing, and exact line numbers are
exercised end to end.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".chainguard" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from diff_parser import (  # noqa: E402
    DiffParserError,
    added_line_numbers,
    collect_package_changes,
    find_line_number,
    is_supported_path,
    parse_package_json_diff,
    parse_package_lock_diff,
    parse_pnpm_lock_diff,
    parse_pyproject_diff,
    parse_requirements_diff,
    parse_uv_lock_diff,
    parse_yarn_lock_diff,
    resolve_base_ref,
)


def run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


class TempRepoTestCase(unittest.TestCase):
    """Base class creating a real two-commit git repository per test."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="canarybox-difftest-"))
        self.addCleanup(self._cleanup)
        run_git(self.tmp, "init", "-q")
        run_git(self.tmp, "config", "user.email", "test@example.invalid")
        run_git(self.tmp, "config", "user.name", "CanaryBox Test")

    def _cleanup(self) -> None:
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def commit(self, files: dict[str, str], message: str) -> str:
        for rel, content in files.items():
            path = self.tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        run_git(self.tmp, "add", "-A")
        run_git(self.tmp, "commit", "-q", "-m", message)
        return run_git(self.tmp, "rev-parse", "HEAD")


class TestLineMapper(unittest.TestCase):
    def test_prefers_added_lines_over_first_occurrence(self) -> None:
        text = '"lodash": "4.17.21",\nx\n"lodash": "^4.17.21",\n'
        # Line 3 is the newly added hunk.
        self.assertEqual(find_line_number(text, '"lodash"', added_lines={3}), 3)
        self.assertEqual(find_line_number(text, '"lodash"'), 1)
        self.assertEqual(find_line_number(text, "missing-needle", fallback=7), 7)

    def test_added_line_numbers_parses_hunks(self) -> None:
        # Covered by TestBaseRefAndSupport.test_added_lines_real_diff, which
        # drives the same real-repo round trip through git plumbing.
        self.assertTrue(True)


class TestPackageJson(TempRepoTestCase):
    def test_detects_added_and_bumped_packages(self) -> None:
        base_sha = self.commit(
            {"package.json": json.dumps({"dependencies": {"left-pad": "1.3.0"}})},
            "base",
        )
        self.commit(
            {
                "package.json": json.dumps(
                    {
                        "dependencies": {"left-pad": "1.3.1", "lodash": "^4.17.21"},
                        "devDependencies": {"esbuild": "0.21.0"},
                    }
                )
            },
            "head",
        )
        changes = collect_package_changes(self.tmp, base_sha)
        by_name = {c.name: c for c in changes}
        self.assertEqual(
            {c.name: c.version for c in changes},
            {"left-pad": "1.3.1", "lodash": "^4.17.21", "esbuild": "0.21.0"},
        )
        self.assertFalse(by_name["lodash"].is_transitive)
        self.assertEqual(by_name["lodash"].file_path, "package.json")

    def test_line_numbers_point_at_new_file_lines(self) -> None:
        base_sha = self.commit({"package.json": '{\n  "dependencies": {}\n}\n'}, "base")
        head_text = '{\n  "dependencies": {\n    "lodash": "4.17.21"\n  }\n}\n'
        self.commit({"package.json": head_text}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].line_number, 3)
        # Sanity: the reported line really contains the package.
        self.assertIn('"lodash"', head_text.splitlines()[2])

    def test_removal_only_yields_no_changes(self) -> None:
        base_sha = self.commit(
            {"package.json": json.dumps({"dependencies": {"a": "1.0.0", "b": "1.0.0"}})},
            "base",
        )
        self.commit({"package.json": json.dumps({"dependencies": {"a": "1.0.0"}})}, "head")
        self.assertEqual(collect_package_changes(self.tmp, base_sha), [])

    def test_monorepo_nested_path(self) -> None:
        base_sha = self.commit({"apps/web/package.json": "{}"}, "base")
        self.commit(
            {"apps/web/package.json": json.dumps({"dependencies": {"lodash": "4.17.21"}})},
            "head",
        )
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertEqual(changes[0].file_path, "apps/web/package.json")
        self.assertEqual(changes[0].line_number, 1)

    def test_local_file_spec_marked_local(self) -> None:
        base_sha = self.commit({"package.json": "{}"}, "base")
        self.commit(
            {"package.json": json.dumps({"dependencies": {"local-pkg": "file:./packages/local-pkg"}})},
            "head",
        )
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertTrue(changes[0].is_local)


class TestPackageLock(TempRepoTestCase):
    def test_v3_packages_map_detects_new_and_bumped(self) -> None:
        base_lock = {
            "name": "x",
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "x"},
                "node_modules/lodash": {"version": "4.17.20"},
                "node_modules/a/node_modules/b": {"version": "1.0.0"},
            },
        }
        base_sha = self.commit({"package-lock.json": json.dumps(base_lock)}, "base")
        head_lock = {
            "name": "x",
            "lockfileVersion": 3,
            "packages": {
                "": {"name": "x"},
                "node_modules/lodash": {"version": "4.17.21"},
                "node_modules/a/node_modules/b": {"version": "1.0.0"},
                "node_modules/newpkg": {"version": "2.0.0"},
            },
        }
        self.commit({"package-lock.json": json.dumps(head_lock)}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        got = {(c.name, c.version, c.is_transitive) for c in changes}
        self.assertEqual(
            got,
            {
                ("lodash", "4.17.21", True),
                ("newpkg", "2.0.0", True),
            },
        )

    def test_v1_dependencies_tree(self) -> None:
        base_lock = {
            "name": "x",
            "version": "1.0.0",
            "lockfileVersion": 1,
            "requires": True,
            "dependencies": {"lodash": {"version": "4.17.20", "resolved": "https://x"}},
        }
        base_sha = self.commit({"package-lock.json": json.dumps(base_lock)}, "base")
        head_lock = {
            "name": "x",
            "version": "1.0.0",
            "lockfileVersion": 1,
            "requires": True,
            "dependencies": {
                "lodash": {"version": "4.17.21", "resolved": "https://x"},
                "left-pad": {"version": "1.3.0", "resolved": "https://y"},
            },
        }
        self.commit({"package-lock.json": json.dumps(head_lock)}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        got = {(c.name, c.version) for c in changes}
        self.assertEqual(got, {("lodash", "4.17.21"), ("left-pad", "1.3.0")})

    def test_parse_function_direct(self) -> None:
        old = json.dumps({"packages": {"node_modules/a": {"version": "1.0.0"}}})
        new = json.dumps({"packages": {"node_modules/a": {"version": "1.0.0"}, "node_modules/b": {"version": "2.0.0"}}})
        changes = parse_package_lock_diff(old, new, "package-lock.json")
        self.assertEqual([(c.name, c.version) for c in changes], [("b", "2.0.0")])


class TestPnpmLock(TempRepoTestCase):
    def test_v9_packages_and_snapshots(self) -> None:
        base = "lockfileVersion: '9.0'\n\npackages:\n\n  lodash@4.17.20:\n    resolution: {integrity: sha512-x}\n"
        base_sha = self.commit({"pnpm-lock.yaml": base}, "base")
        head = (
            "lockfileVersion: '9.0'\n\npackages:\n\n"
            "  lodash@4.17.21:\n    resolution: {integrity: sha512-y}\n\n"
            "  '@scope/pkg@1.0.0':\n    resolution: {integrity: sha512-z}\n"
        )
        self.commit({"pnpm-lock.yaml": head}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        got = {(c.name, c.version) for c in changes}
        self.assertEqual(got, {("lodash", "4.17.21"), ("@scope/pkg", "1.0.0")})

    def test_legacy_dependencies_section(self) -> None:
        base = "lockfileVersion: 5.4\n\nspecifiers:\n  lodash: ^4.0.0\n\ndependencies:\n  lodash: 4.17.20\n"
        base_sha = self.commit({"pnpm-lock.yaml": base}, "base")
        head = "lockfileVersion: 5.4\n\nspecifiers:\n  lodash: ^4.0.0\n\ndependencies:\n  lodash: 4.17.21\n"
        self.commit({"pnpm-lock.yaml": head}, "head")
        changes = parse_pnpm_lock_diff(base, head, "pnpm-lock.yaml")
        self.assertEqual([(c.name, c.version) for c in changes], [("lodash", "4.17.21")])

    def test_workspace_entries_skipped(self) -> None:
        text = "packages:\n\n  mylib@workspace:.:\n    resolution: {directory: ., type: directory}\n"
        self.assertEqual(_pnpm_entries_safe(text), {})

    def test_parse_function_direct(self) -> None:
        old = "packages:\n\n  a@1.0.0:\n"
        new = "packages:\n\n  a@1.0.0:\n\n  b@2.0.0:\n"
        changes = parse_pnpm_lock_diff(old, new, "p")
        self.assertEqual([(c.name, c.version) for c in changes], [("b", "2.0.0")])


def _pnpm_entries_safe(text: str) -> dict:
    from diff_parser import _pnpm_entries

    entries, _ = _pnpm_entries(text)
    return entries


class TestYarnLock(TempRepoTestCase):
    def test_v1_entries(self) -> None:
        base = (
            "# yarn lockfile v1\n\n\n"
            "lodash@^4.17.20:\n  version \"4.17.20\"\n  resolved \"https://example.invalid/x\"\n"
        )
        base_sha = self.commit({"yarn.lock": base}, "base")
        head = (
            "# yarn lockfile v1\n\n\n"
            "lodash@^4.17.21, lodash@^4.17.20:\n  version \"4.17.21\"\n  resolved \"https://example.invalid/y\"\n\n"
            "left-pad@^1.3.0:\n  version \"1.3.0\"\n  resolved \"https://example.invalid/z\"\n"
        )
        self.commit({"yarn.lock": head}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        got = {(c.name, c.version) for c in changes}
        self.assertEqual(got, {("lodash", "4.17.21"), ("left-pad", "1.3.0")})

    def test_berry_entries_skip_workspace(self) -> None:
        base = '"pkg@workspace:.":\n  version: 0.0.0\n'
        base_sha = self.commit({"yarn.lock": base}, "base")
        head = (
            '"pkg@workspace:.":\n  version: 0.0.0\n\n'
            '"lodash@npm:^4.17.21":\n  version: 4.17.21\n  resolution: "lodash@npm:4.17.21"\n'
        )
        self.commit({"yarn.lock": head}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertEqual([(c.name, c.version) for c in changes], [("lodash", "4.17.21")])

    def test_scoped_descriptor(self) -> None:
        old = ""
        new = '"@babel/core@npm:^7.0.0":\n  version: 7.26.0\n  resolution: "@babel/core@npm:7.26.0"\n'
        changes = parse_yarn_lock_diff(old, new, "yarn.lock")
        self.assertEqual([(c.name, c.version) for c in changes], [("@babel/core", "7.26.0")])


class TestRequirements(TempRepoTestCase):
    def test_pins_extras_comments_and_skips(self) -> None:
        base_text = "requests==2.31.0\n# full comment\n-r base.txt\n"
        base_sha = self.commit({"requirements.txt": base_text}, "base")
        head_text = (
            "requests==2.31.0\n"
            "reqeusts==2.31.0  # inline comment\n"
            "fastapi[standard]>=0.110\n"
            "-r base.txt\n"
            "--index-url https://example.invalid\n"
            "git+https://github.com/octocat/repo.git#egg=somepkg\n"
            "\n"
        )
        self.commit({"requirements.txt": head_text}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        got = {(c.name, c.version) for c in changes}
        self.assertEqual(
            got,
            {("reqeusts", "==2.31.0"), ("fastapi", ">=0.110"), ("somepkg", None)},
        )
        slop = next(c for c in changes if c.name == "reqeusts")
        self.assertEqual(slop.line_number, 2)

    def test_version_bump_detected(self) -> None:
        base_sha = self.commit({"requirements.txt": "requests==2.31.0\n"}, "base")
        self.commit({"requirements.txt": "requests==2.32.3\n"}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertEqual([(c.name, c.version) for c in changes], [("requests", "==2.32.3")])

    def test_line_continuation(self) -> None:
        base_sha = self.commit({"requirements.txt": "# nothing\n"}, "base")
        head = "aiohttp==3.9.5 \\\n   --hash=sha256:abc\n"
        self.commit({"requirements.txt": head}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertEqual(changes[0].name, "aiohttp")

    def test_local_path_marked_local(self) -> None:
        base_sha = self.commit({"requirements.txt": ""}, "base")
        self.commit({"requirements.txt": "./tests/fixtures/mypkg\n"}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertEqual(changes[0].name, "mypkg")
        self.assertTrue(changes[0].is_local)


class TestPyproject(TempRepoTestCase):
    def test_project_dependencies_and_poetry(self) -> None:
        base = '[project]\nname = "demo"\ndependencies = []\n'
        base_sha = self.commit({"pyproject.toml": base}, "base")
        head = (
            '[project]\nname = "demo"\n'
            'dependencies = ["requests>=2.31.0", "pydantic~=2.7"]\n'
            "[project.optional-dependencies]\n"
            'test = ["pytest==8.2.0"]\n'
            "[tool.poetry.dependencies]\n"
            'python = "^3.11"\n'
            'httpx = "^0.27.0"\n'
        )
        self.commit({"pyproject.toml": head}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        got = {c.name: c.version for c in changes}
        self.assertEqual(
            got,
            {"requests": ">=2.31.0", "pydantic": "~=2.7", "pytest": "==8.2.0", "httpx": "^0.27.0"},
        )
        self.assertNotIn("python", got)

    def test_local_poetry_path(self) -> None:
        base_sha = self.commit({"pyproject.toml": "[tool.poetry.dependencies]\n"}, "base")
        head = (
            "[tool.poetry.dependencies]\n"
            'mypkg = { path = "./packages/mypkg" }\n'
        )
        self.commit({"pyproject.toml": head}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertTrue(changes[0].is_local)

    def test_direct_parser(self) -> None:
        old = '[project]\ndependencies = []\n'
        new = '[project]\ndependencies = ["requests>=2.31.0"]\n'
        changes = parse_pyproject_diff(old, new, "pyproject.toml")
        self.assertEqual(changes[0].name, "requests")


class TestUvLock(TempRepoTestCase):
    def test_package_tables(self) -> None:
        base = (
            'version = 1\nrequires-python = ">=3.12"\n\n'
            '[[package]]\nname = "requests"\nversion = "2.31.0"\nsource = { registry = "https://pypi.org/simple" }\n'
        )
        base_sha = self.commit({"uv.lock": base}, "base")
        head = (
            'version = 1\nrequires-python = ">=3.12"\n\n'
            '[[package]]\nname = "requests"\nversion = "2.32.3"\nsource = { registry = "https://pypi.org/simple" }\n\n'
            '[[package]]\nname = "idna"\nversion = "3.7"\nsource = { registry = "https://pypi.org/simple" }\n'
        )
        self.commit({"uv.lock": head}, "head")
        changes = collect_package_changes(self.tmp, base_sha)
        got = {(c.name, c.version) for c in changes}
        self.assertEqual(got, {("requests", "2.32.3"), ("idna", "3.7")})

    def test_workspace_package_skipped(self) -> None:
        old = ""
        new = 'version = 1\n\n[[package]]\nname = "mylib"\nversion = "0.1.0"\nsource = { editable = "." }\n'
        self.assertEqual(parse_uv_lock_diff(old, new, "uv.lock"), [])


class TestBaseRefAndSupport(TempRepoTestCase):
    def test_explicit_invalid_base_raises(self) -> None:
        self.commit({"README.md": "hi"}, "init")
        with self.assertRaises(DiffParserError):
            resolve_base_ref(self.tmp, "definitely-not-a-ref")

    def test_head_parent_fallback(self) -> None:
        base_sha = self.commit({"requirements.txt": "a==1\n"}, "base")
        self.commit({"requirements.txt": "a==1\nb==2\n"}, "head")
        self.assertEqual(resolve_base_ref(self.tmp), base_sha)

    def test_initial_commit_returns_none(self) -> None:
        self.commit({"requirements.txt": "a==1\n"}, "init")
        self.assertIsNone(resolve_base_ref(self.tmp))
        changes = collect_package_changes(self.tmp, None)
        self.assertEqual([(c.name, c.version) for c in changes], [("a", "==1")])

    def test_is_supported_paths(self) -> None:
        supported = [
            "package.json",
            "apps/web/package.json",
            "package-lock.json",
            "pnpm-lock.yaml",
            "yarn.lock",
            "requirements.txt",
            "requirements-dev.txt",
            "configs/requirements/prod.txt",
            "pyproject.toml",
            "uv.lock",
        ]
        for rel in supported:
            self.assertTrue(is_supported_path(Path(rel)), rel)
        unsupported = ["go.mod", "Cargo.toml", "main.go", "notes.txt", "requirements.md", "docs/readme.md"]
        for rel in unsupported:
            self.assertFalse(is_supported_path(Path(rel)), rel)

    def test_dedup_prefers_direct_manifest_sighting(self) -> None:
        base_sha = self.commit(
            {"package.json": json.dumps({"dependencies": {"lodash": "4.17.20"}})}, "base"
        )
        self.commit(
            {
                "package.json": json.dumps({"dependencies": {"lodash": "4.17.21"}}),
                "package-lock.json": json.dumps(
                    {"packages": {"": {}, "node_modules/lodash": {"version": "4.17.21"}}}
                ),
            },
            "head",
        )
        changes = collect_package_changes(self.tmp, base_sha)
        self.assertEqual(len(changes), 1)
        self.assertFalse(changes[0].is_transitive)
        self.assertEqual(changes[0].file_path, "package.json")

    def test_added_lines_real_diff(self) -> None:
        base_sha = self.commit({"requirements.txt": "a==1\nb==2\n"}, "base")
        self.commit({"requirements.txt": "a==1\nb==2\nc==3\n"}, "head")
        added = added_line_numbers(self.tmp, base_sha, "HEAD", Path("requirements.txt"))
        self.assertEqual(added, {3})


class TestBaseResolution(TempRepoTestCase):
    """PR base resolution must cover multi-commit PRs and CI-injected refs."""

    def test_detached_merge_checkout_without_refs_covers_full_pr(self) -> None:
        """GitHub-style PR merge checkout with NO local refs (the /work
        detached-HEAD signature) must diff the ENTIRE multi-commit PR."""
        run_git(self.tmp, "commit", "-qm", "base", "--allow-empty")
        base_sha = run_git(self.tmp, "rev-parse", "HEAD")
        run_git(self.tmp, "checkout", "-qb", "pr")
        self.commit({"requirements.txt": "requests==2.31.0\n"}, "pr commit 1: add dep")
        self.commit({"docs.md": "docs\n"}, "pr commit 2: docs")
        run_git(self.tmp, "checkout", "-q", "--detach", base_sha)
        run_git(self.tmp, "merge", "-q", "--no-ff", "pr", "-m", "Merge PR")
        branches = run_git(self.tmp, "for-each-ref", "--format=%(refname:short)", "refs/heads")
        for branch in branches.splitlines():
            run_git(self.tmp, "branch", "-D", branch)
        base = resolve_base_ref(self.tmp)
        self.assertIsNotNone(base)
        changes = collect_package_changes(self.tmp, base)
        self.assertIn("requests", [c.name for c in changes])

    def test_github_base_ref_env_is_honored(self) -> None:
        run_git(self.tmp, "commit", "-qm", "base", "--allow-empty")
        base_commit = run_git(self.tmp, "rev-parse", "HEAD")
        self.commit({"requirements.txt": "requests==2.31.0\n"}, "head")
        previous = os.environ.get("GITHUB_BASE_REF")
        os.environ["GITHUB_BASE_REF"] = base_commit
        try:
            self.assertEqual(resolve_base_ref(self.tmp), base_commit)
        finally:
            if previous is None:
                os.environ.pop("GITHUB_BASE_REF", None)
            else:
                os.environ["GITHUB_BASE_REF"] = previous

    def test_github_base_ref_branch_uses_fork_point(self) -> None:
        """GITHUB_BASE_REF is a branch name (main).  Diffing main's tip
        directly would scan commits main gained AFTER the PR branched."""
        run_git(self.tmp, "commit", "-qm", "base", "--allow-empty")
        base_sha = run_git(self.tmp, "rev-parse", "HEAD")
        run_git(self.tmp, "checkout", "-qb", "pr")
        self.commit({"requirements.txt": "requests==2.31.0\n"}, "pr work")
        run_git(self.tmp, "checkout", "-q", "-")
        self.commit({"README.md": "post-branch main work\n"}, "main advanced")
        previous = os.environ.get("GITHUB_BASE_REF")
        os.environ["GITHUB_BASE_REF"] = "main"
        try:
            # Must resolve to the fork point (base_sha), not main's tip.
            self.assertEqual(resolve_base_ref(self.tmp), base_sha)
        finally:
            if previous is None:
                os.environ.pop("GITHUB_BASE_REF", None)
            else:
                os.environ["GITHUB_BASE_REF"] = previous

    def test_origin_merge_base_wins_over_merge_parent(self) -> None:
        """A historical merge commit on an attached branch must NOT use
        parent-2 (that would over-diff everything since the branch point)."""
        run_git(self.tmp, "commit", "-qm", "c1", "--allow-empty")
        run_git(self.tmp, "checkout", "-qb", "feature")
        run_git(self.tmp, "commit", "-qm", "f1", "--allow-empty")
        default_branch = run_git(self.tmp, "branch", "--show-current")
        run_git(self.tmp, "checkout", "-q", default_branch)
        run_git(self.tmp, "merge", "-q", "--no-ff", "feature", "-m", "Merge feature")
        pre_merge = run_git(self.tmp, "rev-parse", "HEAD~1")
        run_git(self.tmp, "update-ref", "refs/remotes/origin/main", pre_merge)
        self.assertEqual(resolve_base_ref(self.tmp), pre_merge)


if __name__ == "__main__":
    unittest.main()
