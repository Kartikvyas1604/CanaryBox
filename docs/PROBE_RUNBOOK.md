# CanaryBox — Live Chainguard Probe Runbook

This is the only remaining work between the current local-verified state
(216 tests green on macOS **and** Debian Linux) and the live gates. It
requires a GitHub account + push access and a Chainguard Checks-enabled
repository — nothing else.

## Phase 0 — Install chainctl (5 min)

```bash
# macOS / Linux
brew install chainguard-dev/tap/chainctl   # or: see chainctl releases page
chainctl version
```

## Phase 1 — Gate 1: config validation ✅ EXECUTED (real output)

```bash
cd <your-repo-with-.chainguard>
chainctl checks validate .
echo "exit=$?"     # expect 0
```

**Executed 2026-12-31 with chainctl (darwin/arm64). Real transcript:**

First run — the validator **caught a real bug** that would have failed
every live PR (string `cmd:` is safe-split with NO shell behind it, so
`#` comments and `if/elif/fi` shell syntax are refused):

```text
$ chainctl checks validate .
.chainguard/ci/canarybox.yaml:31:10: check detonate: cmd "...": unquoted
shell metacharacter '#': a string `cmd:` is safe-split with no shell
behind it (no pipes, redirects, globs, or expansion) — quote the
character, or write `cmd: [sh, -c, "..."]` to opt into a shell explicitly
Error: the checks configuration is refused: 1 problem
EXIT=1
```

Fix applied (`cmd: [sh, -c, ...]` explicit shell opt-in), second run:

```text
$ chainctl checks validate .
workflow canarybox (.chainguard/ci/canarybox.yaml)
ok: the document lowers
EXIT=0
```

**Gate 1: PASS — `chainctl checks validate .` exits 0 with zero problems.**
The cmd form was additionally smoke-tested: the `sh -c` string resolves
`PY=python3` (or `python3.13`) and `exec`s the check script.

## Phase 2 — Gate 3: probe PR (10 min)

**FAST PATH — sandbox-plane run, NO GitHub PR needed (recommended first):**
`chainctl` can execute the check on Chainguard's own sandbox plane
directly from a local commit, advisory:

```bash
chainctl auth login --audience https://console-api.enforce.dev   # browser sign-in (you)
chainctl checks accept-terms                                     # if prompted
chainctl checks run .                                            # live microVM run
chainctl checks describe / chainctl checks logs / chainctl checks events   # evidence
chainctl checks egress                                           # verify off-list refusals
```

This answers — without opening a single PR — whether Wolfi packages
resolve, whether `PROBE_STRACE=OK/BLOCKED`, and the real boot + fast-path
time with `gcc`+`glibc-dev`. Record the outputs in VERIFICATION.md Gate 3.
(A `--parent` group is required: pass `--parent <group>` or set
`$CHAINCTL_SANDBOX_GROUP`.)

**PR path** (also validates the PR-integration UI): create
`.chainguard/ci/probe.yaml` **on a test branch** (never merge it; delete
it after). NOTE: use `cmd:` — the same field the production workflow
uses; a string `cmd:` is safe-split with NO shell behind it, so shell
syntax requires the explicit `[sh, -c, ...]` form (caught by the real
`chainctl checks validate .` run — see Gate 1):

```yaml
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
    - gcc
    - glibc-dev
checks:
  probe:
    cmd:
      - sh
      - -c
      - >-
        echo "=== RUNTIME FACTS ===";
        (python3 --version 2>&1 || python3.13 --version);
        command -v python3 python3.13 pip node npm strace gcc || true;
        git --version;
        echo "=== STRACE PROBE ===";
        if strace -f -e trace=openat,connect,execve true >/dev/null 2>&1; then echo "PROBE_STRACE=OK"; else echo "PROBE_STRACE=BLOCKED"; fi;
        echo "=== GIT SHAPE IN /work ===";
        git log -n 3 --decorate=full || true;
        git status --short --branch || true;
        echo "=== BASE ENV VARS ===";
        env | grep -iE "chainguard|github|base|revision" || true;
        echo "=== PR DIFF SANITY (this PR adds one requirements line) ===";
        cat requirements.txt 2>/dev/null || true
```

Open the PR with **two commits**: (1) probe.yaml, (2) one line
`reqeusts==2.31.0` in `requirements.txt` — this simultaneously verifies
the multi-commit diff path.

**Record in VERIFICATION.md Gate 3:**

| Question | Where to look | Why it matters |
|---|---|---|
| `PROBE_STRACE` value | probe output | `OK` → keep `gcc/glibc-dev` optional; `BLOCKED` → shim fallback is load-bearing, keep the toolchain |
| Wolfi package names | env build success/failure | fix any name mismatch (1 line) |
| `env` base vars | probe output | confirms whether `CHAINGUARD_BASE_REVISION` exists |
| `git log` shape | probe output | merge commit (PR checkout) → parent-1 path; branch tip → verify fork-point resolution |
| Check runtime | check duration | compare to the <25s single-package budget |
| Annotation rendering | the PR's check UI | confirm `::error file=...,line=...` renders inline; adjust only `format_pr_annotation()` (isolated 1-line change) |
| `ld_preload_shim` layer | run summary | only appears when strace is unavailable AND gcc compiled |

## Phase 3 — Gate 4: Best-Save PR (10 min)

On the probe branch, remove the `reqeusts==2.31.0` line and push. The
**same PR** must go from red → green with no check edits.

Record both check-run URLs in VERIFICATION.md Gate 4.

## Phase 4 — Gate 5: Blind-Repo Matrix (per repo, ~10 min)

Copy `.chainguard/` untouched into five public repos and open one PR
each:

| # | Repo | PR content | Expected |
|---|---|---|---|
| 1 | Node/TS | add `lodash@^4.17.21` | green, 0 findings |
| 2 | Python | add `requests==2.31.0` | green, 0 findings |
| 3 | Node lockfile | bump a transitive dep in `package-lock.json` | green (audited + detonated) |
| 4 | Go or Rust | any code change | green, fast path <2s |
| 5 | any | add `reqeusts==2.31.0` | **red**: `CBX-005` + `requirements.txt:1` + remediation block |

Record all five PR URLs in VERIFICATION.md Gate 5 and README.

## Phase 5 — The 90-second finale demo

1. Open a PR adding `reqeusts==2.31.0` (or the local `npm-cred-stealer`
   fixture via `file:`).
2. Show the check failing in the PR UI with the annotation + remediation
   block.
3. Feed the check log to your AI coding agent (Claude Code / any MCP
   client) — the `=== CANARYBOX REMEDIATION ===` tail tells it the exact
   line and fix command.
4. Let the agent push the fix; the same PR turns green.

Record the video, link it from README.

---

## gcc / glibc-dev decision (the one open tradeoff)

- If `PROBE_STRACE=OK`: the shim is not needed on Chainguard. You may
  remove `gcc` + `glibc-dev` from `environment.packages` (1-line) to
  shave environment-boot time from every PR — at the cost of losing the
  ptrace-blocked fallback if Chainguard ever tightens its policy.
- Recommendation: keep them. The fallback preserves kernel-layer
  detection under policy changes, and boot cost is a one-time constant
  per check run, not per package.
- Measure both ways on the probe PR and record the boot times — data
  beats preference.
