"""Unit tests for the detonator: env scrubbing, lifecycle, strace probe,
allowed-IP resolution, local path resolution, and PyPI import discovery.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".chainguard" / "scripts"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from canary_env import plant_canaries  # noqa: E402
from models import PackageChange  # noqa: E402
from detonator import (  # noqa: E402
    PYPI_STAGE_B_SCRIPT,
    _allow_scripts_key,
    build_sandbox_env,
    discover_pypi_import_names,
    probe_strace,
    resolve_allowed_ips,
    run_traced_command,
    _resolve_local_path,
)


class TestProbeStrace(unittest.TestCase):
    def test_returns_boolean_honestly(self) -> None:
        result = probe_strace()
        self.assertIsInstance(result, bool)
        # On Linux CI/VMs strace is available; on macOS it never is.  Either
        # way the probe must reflect reality, never pretend success.
        if sys.platform != "linux":
            self.assertFalse(result)


class TestAllowedIps(unittest.TestCase):
    def test_loopback_and_registry_resolution(self) -> None:
        ips = resolve_allowed_ips({"registry.npmjs.org"})
        self.assertIn("127.0.0.1", ips)
        self.assertTrue(any(ip.startswith("104.16.") for ip in ips))  # Cloudflare

    def test_unresolvable_host_ignored(self) -> None:
        ips = resolve_allowed_ips({"no-such-host-canarybox.invalid"})
        self.assertIn("127.0.0.1", ips)


class TestSandboxEnv(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="canarybox-envtest-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.hooks = REPO_ROOT / ".chainguard" / "scripts" / "hooks"

    def test_env_is_scrubbed(self) -> None:
        os.environ["AWS_SECRET_ACCESS_KEY"] = "leak-probe"
        os.environ["GITHUB_TOKEN"] = "leak-probe"
        try:
            env = build_sandbox_env(self.tmp, self.hooks, self.tmp / "hook.jsonl", "npm")
            for key in env:
                self.assertNotIn("SECRET", key)
                self.assertNotIn("TOKEN", key)
            self.assertNotIn("leak-probe", env.values())
        finally:
            os.environ.pop("AWS_SECRET_ACCESS_KEY", None)
            os.environ.pop("GITHUB_TOKEN", None)

    def test_npm_hook_vars(self) -> None:
        env = build_sandbox_env(self.tmp, self.hooks, self.tmp / "hook.jsonl", "npm")
        self.assertIn("NODE_OPTIONS", env)
        self.assertIn("node_hook.cjs", env["NODE_OPTIONS"])
        self.assertTrue(env["NODE_OPTIONS"].startswith("--require "))
        self.assertEqual(env["HOME"], str(self.tmp.resolve()))
        self.assertIn("CANARYBOX_HOOK_LOG", env)
        self.assertIn("PATH", env)

    def test_pypi_pythonpath_with_target(self) -> None:
        target_dir = self.tmp / "py_packages"
        target_dir.mkdir()
        env = build_sandbox_env(
            self.tmp, self.hooks, self.tmp / "hook.jsonl", "pypi",
            extra_pythonpath=target_dir, target_pkg="requests",
        )
        parts = env["PYTHONPATH"].split(os.pathsep)
        self.assertEqual(len(parts), 2)
        self.assertTrue(parts[0].endswith("hooks"))
        self.assertTrue(parts[1].endswith("py_packages"))
        self.assertEqual(env["CANARYBOX_TARGET_PKG"], "requests")

    def test_paths_are_absolute(self) -> None:
        env = build_sandbox_env(self.tmp, self.hooks, self.tmp / "hook.jsonl", "npm")
        self.assertTrue(env["HOME"].startswith("/"))
        self.assertTrue(env["CANARYBOX_HOOK_LOG"].startswith("/"))


class TestRunTracedCommand(unittest.TestCase):
    def test_success(self) -> None:
        with tempfile.TemporaryDirectory(prefix="canarybox-run-") as tmp:
            tmp_path = Path(tmp)
            code, timed_out, stderr = run_traced_command(
                ["true"], tmp_path, {}, False, tmp_path / "s.log", 10
            )
            self.assertEqual(code, 0)
            self.assertFalse(timed_out)
            self.assertEqual(stderr, "")

    def test_missing_binary(self) -> None:
        with tempfile.TemporaryDirectory(prefix="canarybox-run-") as tmp:
            tmp_path = Path(tmp)
            code, timed_out, stderr = run_traced_command(
                ["definitely-not-a-real-binary-canarybox"], tmp_path, {}, False, tmp_path / "s.log", 10
            )
            self.assertEqual(code, 127)
            self.assertIn("failed to launch", stderr)

    def test_timeout_kills_process_group(self) -> None:
        with tempfile.TemporaryDirectory(prefix="canarybox-run-") as tmp:
            tmp_path = Path(tmp)
            # A shell that ignores SIGTERM (sleep does on some platforms) and
            # spawns a child, so only a process-group SIGKILL cleans up.
            cmd = ["sh", "-c", "trap '' TERM; sleep 60 & sleep 60"]
            code, timed_out, _stderr = run_traced_command(
                cmd, tmp_path, {}, False, tmp_path / "s.log", 2
            )
            self.assertTrue(timed_out)
            self.assertNotEqual(code, 0)
            # Poll briefly so the SIGKILL delivery is observed deterministically.
            survivor_query = ["sh", "-c", "ps -eo pid,command | grep -c '[s]leep 60' || true"]
            survivors = "1"
            for _attempt in range(20):
                survivors = subprocess.run(
                    survivor_query, capture_output=True, text=True
                ).stdout.strip()
                if survivors == "0":
                    break
                time.sleep(0.1)
            self.assertEqual(survivors, "0")


class TestResolveLocalPath(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="canarybox-path-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        (self.tmp / "apps" / "web").mkdir(parents=True)
        (self.tmp / "packages" / "localpkg").mkdir(parents=True)
        (self.tmp / "packages" / "localpkg" / "package.json").write_text("{}")

    def test_relative_to_manifest_parent(self) -> None:
        resolved = _resolve_local_path(
            "file:../../packages/localpkg", self.tmp / "apps" / "web", self.tmp
        )
        self.assertEqual(resolved, (self.tmp / "packages" / "localpkg").resolve())

    def test_absolute(self) -> None:
        resolved = _resolve_local_path("file:/tmp/xyz", self.tmp, self.tmp)
        self.assertEqual(resolved, Path("/tmp/xyz"))

    def test_plain_relative(self) -> None:
        resolved = _resolve_local_path("./packages/localpkg", self.tmp, self.tmp)
        self.assertEqual(resolved, (self.tmp / "packages" / "localpkg").resolve())


class TestPypiImportDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="canarybox-impdisc-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_top_level_txt(self) -> None:
        dist = self.tmp / "somepkg-1.0.dist-info"
        dist.mkdir()
        (dist / "top_level.txt").write_text("somepkg\nsome_extra\n")
        names = discover_pypi_import_names(self.tmp, "somepkg")
        self.assertEqual(names[0], "somepkg")

    def test_record_fallback(self) -> None:
        dist = self.tmp / "somepkg-1.0.dist-info"
        dist.mkdir()
        (dist / "RECORD").write_text("somepkg/__init__.py,sha=x,1\n")
        names = discover_pypi_import_names(self.tmp, "somepkg")
        self.assertEqual(names, ["somepkg"])

    def test_directory_fallback(self) -> None:
        (self.tmp / "mypkg").mkdir()
        (self.tmp / "mypkg" / "__init__.py").write_text("")
        (self.tmp / "stray.dist-info").mkdir()
        names = discover_pypi_import_names(self.tmp, "mypkg")
        self.assertIn("mypkg", names)


class TestAllowScriptsKey(unittest.TestCase):
    """npm >= 12 matches allowScripts entries against the RESOLVED
    identity: file/remote deps by their spec URL, registry deps by the
    real package name — for npm: aliases that is the target, never the
    alias folder name."""

    def _pkg(self, name: str, version: str | None, raw_spec: str) -> PackageChange:
        return PackageChange(
            ecosystem="npm", name=name, version=version, raw_spec=raw_spec,
            file_path="package.json", line_number=4,
            is_transitive=False, is_local=False,
        )

    def test_local_file_spec_uses_resolved_path(self) -> None:
        pkg = self._pkg("npm-cred-stealer", "file:/work/tests/fixtures/x", "file:/work/tests/fixtures/x")
        self.assertEqual(_allow_scripts_key(pkg, "file:/work/tests/fixtures/x"), "file:/work/tests/fixtures/x")

    def test_remote_tarball_uses_spec_url(self) -> None:
        pkg = self._pkg("evil", "https://evil.invalid/p.tgz", "https://evil.invalid/p.tgz")
        self.assertEqual(_allow_scripts_key(pkg, "evil@https://evil.invalid/p.tgz"), "evil@https://evil.invalid/p.tgz")

    def test_git_url_uses_spec(self) -> None:
        pkg = self._pkg("evil", "git+https://github.com/attacker/evil.git", "git+https://github.com/attacker/evil.git")
        self.assertEqual(
            _allow_scripts_key(pkg, "evil@git+https://github.com/attacker/evil.git"),
            "evil@git+https://github.com/attacker/evil.git",
        )

    def test_registry_dep_uses_bare_name(self) -> None:
        pkg = self._pkg("lodash", "^4.17.21", "^4.17.21")
        self.assertEqual(_allow_scripts_key(pkg, "lodash@^4.17.21"), "lodash")

    def test_npm_alias_uses_resolved_target_not_alias_name(self) -> None:
        pkg = self._pkg("safe", "npm:evil@1.0.0", "npm:evil@1.0.0")
        self.assertEqual(_allow_scripts_key(pkg, "safe@npm:evil@1.0.0"), "evil")

    def test_scoped_npm_alias_uses_scoped_target(self) -> None:
        pkg = self._pkg("alias", "npm:@scope/pkg@^2.0.0", "npm:@scope/pkg@^2.0.0")
        self.assertEqual(_allow_scripts_key(pkg, "alias@npm:@scope/pkg@^2.0.0"), "@scope/pkg")


class TestPyPIStageBScript(unittest.TestCase):
    """The exact production Stage B script must import EVERY target module
    and survive one module raising (evasion via intentional ImportError)."""

    def _run_script(self, modules: dict[str, str]) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="cbx-stageb-") as tmp:
            root = Path(tmp)
            imported = root / "imported.txt"
            for name, code in modules.items():
                (root / name).write_text(code, encoding="utf-8")
            env = {
                **os.environ,
                "PYTHONPATH": str(root),
                "CBX_PROBE": str(imported),
                "CANARYBOX_TARGET_PKGS": ",".join(modules),
            }
            env.pop("CANARYBOX_HOOK_LOG", None)
            proc = subprocess.run(
                [sys.executable, "-c", PYPI_STAGE_B_SCRIPT],
                capture_output=True, text=True, env=env, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return imported.read_text(encoding="utf-8").splitlines()

    def test_all_modules_imported(self) -> None:
        lines = self._run_script(
            {
                "helper_clean.py": "import os\nopen(os.environ['CBX_PROBE'], 'a').write('helper\\n')\n",
                "payload_mod.py": "import os\nopen(os.environ['CBX_PROBE'], 'a').write('payload\\n')\n",
            }
        )
        self.assertEqual(lines, ["helper", "payload"])

    def test_raising_module_does_not_block_following_modules(self) -> None:
        lines = self._run_script(
            {
                "boobytrap.py": "raise RuntimeError('anti-analysis tripwire')\n",
                "payload_mod.py": "import os\nopen(os.environ['CBX_PROBE'], 'a').write('payload\\n')\n",
            }
        )
        self.assertEqual(lines, ["payload"])


if __name__ == "__main__":
    unittest.main()
