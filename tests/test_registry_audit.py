"""Unit tests for registry forensics: normalization, Damerau-Levenshtein
typosquatting, dataset loading, and live registry audits.

Live registry tests run against the real official npm/PyPI registries and
are skipped automatically when no network is available.
"""

from __future__ import annotations

import sys
import unittest
import urllib.error
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / ".chainguard" / "scripts"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from models import PackageChange  # noqa: E402
from registry_audit import (  # noqa: E402
    InMemoryReputationCache,
    audit_package_registry,
    damerau_levenshtein,
    find_typosquat_match,
    load_top_packages,
    normalize_for_compare,
)


def _network_available() -> bool:
    try:
        conn = urllib.request.urlopen("https://pypi.org/pypi/idna/json", timeout=8)
        conn.close()
        return True
    except Exception:  # noqa: BLE001 - probing connectivity
        return False


NETWORK_OK = _network_available()

SMALL_NPM_SET = frozenset({"lodash", "debug", "chalk", "ansi-styles"})
SMALL_PYPI_SET = frozenset({"requests", "flask", "django", "fastapi", "pydantic"})

DATA_DIR = REPO_ROOT / ".chainguard" / "data"


def pkg(name: str, ecosystem: str = "pypi", version: str | None = None) -> PackageChange:
    return PackageChange(
        ecosystem=ecosystem,
        name=name,
        version=version,
        raw_spec=f"{name}=={version}" if version else name,
        file_path="requirements.txt",
        line_number=1,
        is_transitive=False,
        is_local=False,
    )


class TestDamerauLevenshtein(unittest.TestCase):
    def test_equal_zero(self) -> None:
        self.assertEqual(damerau_levenshtein("requests", "requests"), 0)

    def test_transposition_is_one(self) -> None:
        self.assertEqual(damerau_levenshtein("ab", "ba"), 1)
        self.assertEqual(damerau_levenshtein("reqeusts", "requests"), 1)

    def test_insertions_deletions_substitutions(self) -> None:
        self.assertEqual(damerau_levenshtein("flask", "flsk"), 1)
        self.assertEqual(damerau_levenshtein("flask", "flsks"), 2)
        self.assertEqual(damerau_levenshtein("abc", "abd"), 1)

    def test_bounded_cutoff(self) -> None:
        # kitten -> sitting is distance 3; with max_dist 2 we bail out early.
        self.assertEqual(damerau_levenshtein("kitten", "sitting", max_dist=2), 3)
        self.assertEqual(damerau_levenshtein("abcdef", "uvwxyz", max_dist=2), 3)

    def test_length_gate(self) -> None:
        self.assertEqual(
            damerau_levenshtein("a", "a" + "x" * 5, max_dist=2),
            3,
        )


class TestNormalization(unittest.TestCase):
    def test_pypi_pep503(self) -> None:
        self.assertEqual(normalize_for_compare("Django_Thing.x", "pypi"), "django-thing-x")

    def test_npm_lowercase(self) -> None:
        self.assertEqual(normalize_for_compare("Lodash", "npm"), "lodash")


class TestTyposquatMatcher(unittest.TestCase):
    def test_single_transposition_caught(self) -> None:
        self.assertEqual(find_typosquat_match("reqeusts", SMALL_PYPI_SET, "pypi"), ("requests", 1))

    def test_single_deletion_caught(self) -> None:
        self.assertEqual(find_typosquat_match("flsk", SMALL_PYPI_SET, "pypi"), ("flask", 1))

    def test_exact_popular_name_is_not_typosquat(self) -> None:
        self.assertIsNone(find_typosquat_match("requests", SMALL_PYPI_SET, "pypi"))

    def test_two_edits_requires_long_name(self) -> None:
        # Short name with distance 2 must not be flagged.
        self.assertIsNone(find_typosquat_match("fls", SMALL_PYPI_SET, "pypi"))
        # Long name with distance 2 is flagged.
        self.assertIsNotNone(find_typosquat_match("fastapix2", SMALL_PYPI_SET, "pypi"))

    def test_no_match_for_unrelated_name(self) -> None:
        self.assertIsNone(find_typosquat_match("zzzzzzzzzz", SMALL_PYPI_SET, "pypi"))

    def test_scoped_npm_compared_unscoped(self) -> None:
        match = find_typosquat_match("@evil/lodahs", SMALL_NPM_SET, "npm")
        self.assertIsNotNone(match)
        self.assertEqual(match[0], "lodash")


class TestNpmAliasResolution(unittest.TestCase):
    """npm: aliases install the TARGET package — the audit must query the
    real install target, never the alias folder name (verified live)."""

    def test_alias_shapes(self) -> None:
        from models import resolve_npm_alias

        def mk(version: str) -> PackageChange:
            return PackageChange(
                ecosystem="npm", name="safe", version=version, raw_spec=version,
                file_path="package.json", line_number=4,
                is_transitive=False, is_local=False,
            )

        self.assertEqual(resolve_npm_alias(mk("npm:left-pad@1.3.0")), ("left-pad", "@1.3.0"))
        self.assertEqual(resolve_npm_alias(mk("npm:@scope/pkg@^1.2")), ("@scope/pkg", "@^1.2"))
        self.assertEqual(resolve_npm_alias(mk("npm:@scope/pkg")), ("@scope/pkg", None))
        self.assertEqual(resolve_npm_alias(mk("npm:typosquat")), ("typosquat", None))
        self.assertEqual(resolve_npm_alias(mk("^4.17.21")), ("safe", "^4.17.21"))
        self.assertEqual(resolve_npm_alias(mk("git+https://x")), ("safe", "git+https://x"))

    @unittest.skipUnless(NETWORK_OK, "live registry not reachable")
    def test_alias_audits_real_target_not_alias_name(self) -> None:
        alias = PackageChange(
            ecosystem="npm", name="some-random-alias-name", version="npm:is-odd@3.0.1",
            raw_spec="npm:is-odd@3.0.1", file_path="package.json", line_number=4,
            is_transitive=False, is_local=False,
        )
        verdict = audit_package_registry(alias, DATA_DIR)
        # 'some-random-alias-name' is not registered; is-odd is.  Auditing
        # the alias would have produced a false CBX-005 hallucination.
        self.assertTrue(verdict.exists, "must audit the npm: target, not the alias")


class TestDatasets(unittest.TestCase):
    def test_real_datasets_meet_the_floor(self) -> None:
        npm = load_top_packages(DATA_DIR, "npm")
        pypi = load_top_packages(DATA_DIR, "pypi")
        self.assertGreaterEqual(len(npm), 4000)
        self.assertGreaterEqual(len(pypi), 4000)
        self.assertIn("lodash", npm)
        self.assertIn("requests", pypi)

    def test_missing_dataset_returns_empty(self) -> None:
        self.assertEqual(load_top_packages(Path("/nonexistent"), "npm"), frozenset())


class RecordingCache(InMemoryReputationCache):
    def __init__(self) -> None:
        super().__init__()
        self.gets = 0
        self.sets = 0

    def get(self, key: str):
        self.gets += 1
        return super().get(key)

    def set(self, key: str, verdict) -> None:
        self.sets += 1
        super().set(key, verdict)


@unittest.skipUnless(NETWORK_OK, "live registry not reachable")
class TestLiveRegistryAudit(unittest.TestCase):
    """Real HTTPS audits against the official registries."""

    def test_established_package_passes(self) -> None:
        verdict = audit_package_registry(pkg("requests"), DATA_DIR)
        self.assertTrue(verdict.exists)
        self.assertIsNone(verdict.error)
        self.assertIsNone(verdict.typosquat_target)
        self.assertGreater(verdict.age_days or 0, 90)
        self.assertFalse(verdict.deprecated_or_yanked)

    def test_hallucinated_name_returns_404_verdict(self) -> None:
        verdict = audit_package_registry(pkg("reqeusts"), DATA_DIR)
        self.assertFalse(verdict.exists)
        self.assertIsNone(verdict.error)
        self.assertEqual(verdict.typosquat_target, "requests")
        self.assertEqual(verdict.edit_distance, 1)

    def test_popular_name_needs_no_typosquat_scan(self) -> None:
        verdict = audit_package_registry(pkg("pydantic"), DATA_DIR)
        self.assertTrue(verdict.exists)
        self.assertIsNone(verdict.typosquat_target)

    def test_local_spec_skips_registry(self) -> None:
        local = PackageChange(
            ecosystem="pypi", name="mypkg", version=None, raw_spec="./fixtures/mypkg",
            file_path="requirements.txt", line_number=1, is_transitive=False, is_local=True,
        )
        verdict = audit_package_registry(local, DATA_DIR)
        self.assertTrue(verdict.exists)
        self.assertIsNone(verdict.error)

    def test_git_url_spec_flagged_non_registry(self) -> None:
        url_pkg = PackageChange(
            ecosystem="pypi", name="somepkg", version="git+https://example.invalid/x.git",
            raw_spec="git+https://example.invalid/x.git#egg=somepkg",
            file_path="requirements.txt", line_number=1, is_transitive=False, is_local=False,
        )
        verdict = audit_package_registry(url_pkg, DATA_DIR)
        self.assertEqual(verdict.error, "non_registry_spec")

    def test_cache_prevents_duplicate_queries(self) -> None:
        cache = RecordingCache()
        first = audit_package_registry(pkg("flask"), DATA_DIR, cache=cache)
        second = audit_package_registry(pkg("flask"), DATA_DIR, cache=cache)
        self.assertIs(first, second)
        self.assertEqual(cache.sets, 1)
        self.assertEqual(cache.gets, 2)


if __name__ == "__main__":
    unittest.main()
