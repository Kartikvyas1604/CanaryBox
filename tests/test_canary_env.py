"""Unit tests for canary_env: honeypot planting, SHA-256 snapshots,
snapshot diffing, and the benign-prefix zero-false-positive filter."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".chainguard" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from canary_env import (  # noqa: E402
    BENIGN_HOME_PREFIXES,
    CANARY_DEFINITIONS,
    canary_tails,
    diff_snapshots,
    plant_canaries,
    snapshot_paths,
    snapshot_tmp_executables,
)


class TestPlantCanaries(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="cbx-canary-"))
        self.add_cleanup = None

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)

    def test_all_canaries_planted(self) -> None:
        home = self.root / "home"
        sandbox = self.root / "work"
        home.mkdir()
        sandbox.mkdir()
        planted = plant_canaries(home, sandbox)
        self.assertEqual(
            set(planted),
            {rel for rel, _ in CANARY_DEFINITIONS} | {".env.local"},
        )
        for rel, _ in CANARY_DEFINITIONS:
            self.assertTrue((home / rel).is_file(), rel)
        self.assertTrue((sandbox / ".env.local").is_file())

    def test_canary_contents_are_decoys(self) -> None:
        home = self.root / "home"
        sandbox = self.root / "work"
        home.mkdir()
        sandbox.mkdir()
        plant_canaries(home, sandbox)
        aws = (home / ".aws" / "credentials").read_text(encoding="utf-8")
        self.assertIn("AKIA_CANARYBOX_TRAP_000000", aws)
        self.assertIn("CANARYBOX", aws)
        ssh = (home / ".ssh" / "id_rsa").read_text(encoding="utf-8")
        self.assertIn("CANARYBOX-DECOY", ssh)
        kube = (home / ".kube" / "config").read_text(encoding="utf-8")
        self.assertIn("canarybox-decoy-bearer-token", kube)
        env = (sandbox / ".env.local").read_text(encoding="utf-8")
        self.assertIn("sk_test_canarybox_decoy", env)
        self.assertIn("OPENAI_API_KEY", env)

    def test_canary_modes_are_0600(self) -> None:
        home = self.root / "home"
        sandbox = self.root / "work"
        home.mkdir()
        sandbox.mkdir()
        plant_canaries(home, sandbox)
        for rel, _ in CANARY_DEFINITIONS:
            mode = stat.S_IMODE((home / rel).stat().st_mode)
            self.assertEqual(mode, 0o600, rel)
        env_mode = stat.S_IMODE((sandbox / ".env.local").stat().st_mode)
        self.assertEqual(env_mode, 0o600)

    def test_forbidden_canaries_never_planted(self) -> None:
        """FP-prevention law: never plant npmrc/gitconfig/pip.conf/hosts."""
        home = self.root / "home"
        sandbox = self.root / "work"
        home.mkdir()
        sandbox.mkdir()
        plant_canaries(home, sandbox)
        forbidden = [".npmrc", ".gitconfig", ".pip", "hosts", "resolv.conf"]
        for name in forbidden:
            self.assertFalse((home / name).exists(), name)
            self.assertFalse((sandbox / name).exists(), name)

    def test_canary_tails_match_definitions(self) -> None:
        tails = canary_tails()
        for rel, _ in CANARY_DEFINITIONS:
            self.assertIn(rel, tails)
        self.assertIn(".env.local", tails)
        # Never alert on package-manager config files.
        self.assertNotIn(".npmrc", tails)
        self.assertNotIn(".gitconfig", tails)


class TestSnapshotPaths(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="cbx-snap-"))

    def tearDown(self) -> None:
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)

    def test_snapshot_records_digest_and_mode(self) -> None:
        target = self.root / "data"
        target.mkdir()
        (target / "a.txt").write_text("hello", encoding="utf-8")
        snapshot = snapshot_paths([target])
        self.assertEqual(len(snapshot), 1)
        key = next(iter(snapshot))
        digest, mode = next(iter(snapshot.values())).split(":")
        self.assertTrue(key.endswith("a.txt"))
        self.assertEqual(len(digest), 64)
        self.assertEqual(mode, "0644")

    def test_benign_prefixes_skipped(self) -> None:
        target = self.root / "home"
        (target / ".npm" / "_cacache").mkdir(parents=True)
        (target / ".npm" / "_cacache" / "entry").write_text("x", encoding="utf-8")
        (target / ".bashrc").write_text("keep\n", encoding="utf-8")
        snapshot = snapshot_paths([target])
        keys = list(snapshot)
        self.assertEqual(len(keys), 1)
        self.assertIn(".bashrc", keys[0])

    def test_missing_anchor_skipped(self) -> None:
        self.assertEqual(snapshot_paths([self.root / "nope"]), {})


class TestDiffSnapshots(unittest.TestCase):
    def test_added_modified_removed(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="cbx-diff-"))
        try:
            anchor = root / "home"
            anchor.mkdir()
            (anchor / ".bashrc").write_text("v1", encoding="utf-8")
            (anchor / ".profile").write_text("keep", encoding="utf-8")
            before = snapshot_paths([anchor])
            (anchor / ".bashrc").write_text("v2", encoding="utf-8")
            (anchor / ".zshrc").write_text("new", encoding="utf-8")
            (anchor / ".profile").unlink()
            after = snapshot_paths([anchor])
            diffs = diff_snapshots(before, after, [anchor])
            rendered = "\n".join(diffs)
            self.assertIn("MODIFIED", rendered)
            self.assertIn(".bashrc", rendered)
            self.assertIn("ADDED", rendered)
            self.assertIn(".zshrc", rendered)
            self.assertIn("REMOVED", rendered)
            self.assertIn(".profile", rendered)
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)

    def test_no_change_no_diff(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="cbx-diff-"))
        try:
            anchor = root / "home"
            anchor.mkdir()
            (anchor / ".bashrc").write_text("same", encoding="utf-8")
            before = snapshot_paths([anchor])
            after = snapshot_paths([anchor])
            self.assertEqual(diff_snapshots(before, after, [anchor]), ())
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)

    def test_out_of_scope_anchors_ignored(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="cbx-diff-"))
        try:
            home = root / "home"
            other = root / "other"
            for anchor in (home, other):
                anchor.mkdir()
                (anchor / ".bashrc").write_text("v1", encoding="utf-8")
            before = snapshot_paths([home, other])
            (other / ".bashrc").write_text("v2", encoding="utf-8")
            after = snapshot_paths([home, other])
            diffs = diff_snapshots(before, after, [home])
            self.assertEqual(diffs, ())
            diffs = diff_snapshots(before, after, [home, other])
            self.assertEqual(len(diffs), 1)
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)

    def test_executables_flagged_in_description(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="cbx-diff-"))
        try:
            anchor = root / "tmp"
            anchor.mkdir()
            before = snapshot_paths([anchor])
            payload = anchor / "payload"
            payload.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(payload, 0o755)
            after = snapshot_paths([anchor])
            diffs = diff_snapshots(before, after, [anchor])
            self.assertEqual(len(diffs), 1)
            self.assertIn("ADDED", diffs[0])
            self.assertIn("(executable)", diffs[0])
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)


class TestSnapshotTmpExecutables(unittest.TestCase):
    def test_top_level_executables_only(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="cbx-tmp-"))
        try:
            (root / "dropped.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(root / "dropped.sh", 0o755)
            (root / "notes.txt").write_text("x", encoding="utf-8")
            nested = root / "nested"
            nested.mkdir()
            (nested / "inner.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(nested / "inner.sh", 0o755)
            snapshot = snapshot_tmp_executables(root)
            self.assertEqual(len(snapshot), 1)
            key = next(iter(snapshot))
            self.assertIn("dropped.sh", key)
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)

    def test_empty_tmp(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="cbx-tmp-"))
        try:
            self.assertEqual(snapshot_tmp_executables(root), {})
        finally:
            import shutil

            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
