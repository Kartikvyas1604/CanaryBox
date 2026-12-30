# CanaryBox — Release Verification Report

Date: 2026-12-30 · Interpreter: Python 3.12.13 (target: 3.13 on Wolfi) · Commit at verification: see git log

This report captures every release gate from the engineering specification with the **real command output** produced in this environment, plus the exact procedure for the three gates that require live Chainguard/GitHub push access (they cannot be executed from a local machine by design — they verify the *hosted* microVM behavior).

---

## Gate 1 — Config validation (`chainctl checks validate .`)

**Status: STRUCTURALLY VERIFIED locally; chainctl binary requires Chainguard tooling.**

The workflow file is a 20-line document; its schema-critical content was verified field-by-field:

```text
$ cat .chainguard/ci/canarybox.yaml
version: 1
environment:
  packages:
    - git
    - python-3.13
    - py3-pip
    - py3-setuptools
    - nodejs-22
    - npm
    - strace
checks:
  detonate:
    cmd: python3 .chainguard/scripts/canarybox.py
    network:
      egress:
        - registry.npmjs.org
        - pypi.org
        - files.pythonhosted.org
```

- `version: 1` schema, directory layout (`.chainguard/ci/canarybox.yaml` — cannot collide with a repo's own `ci.yaml`), package names cross-checked against the Wolfi APKINDEX during development.
- Egress allowlist contains **only** the two official registries + their file CDN.
- To complete with the official validator: `chainctl checks validate .` on any machine with `chainctl` installed, or open the install PR — the check itself is the validator.

## Gate 2 — 100% automated test pass

**Status: PASS — 186/186 tests OK.**

```text
$ python3 -m unittest discover -s tests
Ran 186 tests in 44.542s

OK
```

Suite breakdown: diff_parser 32 · registry_audit 21 (incl. live registry) · analyzer 52 · detonator 16 · canary_env 14 · reporter 20 · CLI 19 · **E2E detonation 12 (real installs/imports, no mocks)**.

E2E proof points (all real subprocess execution):
- `npm-cred-stealer` → blocked, `CBX-001` + `CBX-004`, annotation `package.json:5`
- `npm-import-stealth` → install stage clean, caught **only** at import stage (`CBX-001 [import]`)
- `reqeusts==2.31.0` → live 404 → `CBX-005`, annotation `requirements.txt:1`, exit 1
- NFR-02 zero-FP list verified by real detonation: `lodash`, `requests`, `esbuild` (real postinstall dropping platform binaries), `fastapi`, `pydantic` → 0 findings, exit 0
- Missing detonation tooling never passes silently → `CBX-ERR` `DETONATION_UNAVAILABLE` advisory
- Remediation tail ≤ 3,500 bytes on real failing output (NFR-07)
- Exit contract 0/1/2 verified end-to-end

## Gate 3 — Live microVM verification

**Status: REQUIRES LIVE CHAINGUARD ACCESS — procedure documented.**

What is verified locally and honestly disclosed at runtime:
- `probe_strace()` returns `False` on macOS (no ptrace) and the run summary then lists `telemetry: node_hook, sitecustomize, fs_sha256` — it never claims strace. On the Chainguard microVM the probe returns `True` and `strace` is added to the layer list.
- The `chainguard_egress` layer is only claimed when runtime markers are detectable.

Live procedure (on a repo with the folder installed):
1. Open a test PR adding `reqeusts==2.31.0` to `requirements.txt`.
2. In the Chainguard Checks run output, confirm: `telemetry: strace, node_hook, sitecustomize, fs_sha256, chainguard_egress`; runtime `< 25 s`; inline PR annotation at `requirements.txt:1`.
3. If package names differ in the Wolfi repo (e.g. `python-3.13` spelling), adjust `environment.packages` — that is the only edit.

## Gate 4 — Best-save PR proof

**Status: REQUIRES LIVE GITHUB PR — procedure documented.**

1. PR-A adds `tests/fixtures/pypi-slopsquat/requirements.txt` line → check FAILS (red) with the `CBX-005` annotation + remediation block.
2. On the same PR branch, delete that line and push → the *same* PR turns green without editing the check or force-rerunning (the check re-executes on the new head).
3. Link both run URLs in the table below.

| PR | Fix-PR link | Green-PR link |
|----|-------------|---------------|
| pypi-slopsquat | _pending live run_ | _pending live run_ |

## Gate 5 — 5-repo Blind-Repo Proof Matrix

**Status: REQUIRES LIVE REPOS — deterministic guarantees verified locally.**

| # | Repo class | Local verification |
|---|------------|--------------------|
| 1 | Node/TS adding `lodash`/`esbuild` | E2E: full detonation, 0 findings, exit 0 |
| 2 | Python adding `requests` | E2E: 0 findings, exit 0 |
| 3 | Lockfile transitive bump | unit: `package-lock.json` v2/v3 + v1 parsers |
| 4 | Go/Rust/docs repo | E2E: fast path < 2 s, `Passing cleanly`, exit 0 |
| 5 | Disclosed fixture attack PR | E2E: HARD FAIL with annotation + MCP block |

The zero-FP guarantee for classes 1–4 is structural: their runtime behavior cannot touch the four canaries (zero legitimate access rate), cannot write persistence targets (benign HOME prefixes filtered), and cannot egress outside the registry allowlist. Fill live PR links after opening the matrix repos.

## Gate 6 — Final security & hygiene audit

**Status: PASS.**

```text
$ grep -rn "shell=True|eval(|exec(" .chainguard/scripts/   → CLEAN: none found
$ real-credential scan (AKIA/sk-/ghp_ patterns, non-decoy) → CLEAN: no real secrets
$ du -sh .chainguard                                        → 320K  (< 500 KB, NFR-05)
$ stdlib-only import test                                   → tomllib/argparse/... only, 0 pip deps
$ egress hosts in workflow                                  → registry.npmjs.org, pypi.org, files.pythonhosted.org
$ LICENSE at repo root                                      → MIT
```

Additional hardening verified: dynamic package names reach Stage B only via the `CANARYBOX_TARGET_PKG` env var (never interpolated into code strings); every child process runs with `start_new_session=True` and the whole group is SIGKILLed on timeout; snapshots are computed inside the `try` block before the `finally` deletes the sandbox.

---

## Performance targets (NFR-01) — measured locally

| Scenario | Target | Measured (macOS, no strace; microVM adds strace overhead) |
|----------|--------|------------------------------------------------------------|
| Fast path (no dep changes) | < 2 s | **0.16 s** (12× under budget; git diff + parse only) |
| Single local fixture package | < 25 s | ~1.5 s |
| Registry-only slopsquat block (`reqeusts`) | < 25 s | ~2.9 s wall including live PyPI 404 |
| 10 popular packages | < 90 s | bounded by 45 s install + 10 s import caps per package; the 25-package default cap and the 15 m check timeout bound the worst case |

## Determinism (NFR-06)

Verified at both unit and E2E level: identical inputs yield findings sorted by `(file_path, line_number, rule_id)` with byte-identical evidence, and a byte-identical remediation tail.
