# CanaryBox 🐤📦

**Zero-Trust Supply-Chain Detonation & AI-Slopsquatting Gate — a self-contained, zero-config `.chainguard/` check for Chainguard Checks (and standalone CI security gate). Proven live on Chainguard's microVM: fast path passes in 7 s; a hallucinated dependency is blocked in 13 s; a credential-stealing postinstall is blocked at install stage (`CBX-001` + `CBX-004`); an import-time stealth package is caught at import (`CBX-001`); and real `lodash` + `requests` install/import clean in 14 s with zero false positives — all under `strace, node_hook, sitecustomize, fs_sha256, chainguard_egress`.**

CanaryBox diffs every pull request for **newly added or updated npm and PyPI dependencies** (direct and transitive, 7 manifest/lockfile formats), audits them for **AI slopsquatting and typosquatting against the live official registries**, then **detonates each one at install-time AND import-time** inside an isolated per-package sandbox under kernel syscall tracing (`strace`) with zero-false-positive canary credentials — and emits exact `file:line` PR annotations plus an **MCP-ready remediation payload** that lets Claude Code, Codex, or any coding agent fix the PR on the first retry.

```text
  diff PR ──▶ registry forensics ──▶ detonation (install + import) ──▶ policy ──▶ annotations + MCP fix
                │                        │
                │ 404 → CBX-005 CRITICAL │ canary reads → CBX-001
                │ typosquat → CBX-005/6  │ persistence → CBX-002
                │                        │ pipe-to-shell → CBX-003
                │                        │ egress violation → CBX-004
```

---

## Why

Modern AI coding agents hallucinate package names. Attackers pre-register those hallucinated names ("slopsquatting") or sit on edit-distance-1 typos of popular packages, and a single `npm install` postinstall hook is enough to read `~/.aws/credentials`, backdoor `.git/hooks`, or pipe `curl | sh`. Code review cannot see any of it: the diff looks like one boring version bump.

CanaryBox is the missing gate: **it executes what the PR adds — in a cage — and tells you exactly what it did.**

- **Zero mock, zero stub:** every syscall trace, DNS/IP resolution, registry lookup, lockfile diff, and SHA-256 baseline executes real logic against real data. There are no simulated scans anywhere in the pipeline.
- **Zero config, zero credentials (Blind-Repo Law):** copy `.chainguard/` untouched into any repo — JS/TS, Python, monorepo, Go, Rust, docs-only — and it works. No env vars, no API keys, no setup, no false positives on repos without JS/Python manifests.
- **No LLM calls:** 100% deterministic. Only official registries (npm / PyPI) are contacted.

---

## One-Command Install (Chainguard Checks)

Copy the folder into any repository that uses Chainguard Checks:

```bash
cp -R /path/to/canarybox/.chainguard /path/to/your-repo/
git -C /path/to/your-repo add .chainguard && git -C /path/to/your-repo commit -m "canarybox"
# open a PR — the check runs automatically; nothing else to configure
```

That's it. The check definition (`.chainguard/ci/canarybox.yaml`) uses the **directory layout**, so it never collides with a repo's own `.chainguard/ci.yaml` or any sibling check. The only egress it requests is the two official registries:

```yaml
version: 1
environment:
  packages: [git, python-3.13, py3-pip, py3-setuptools, nodejs-22, npm, strace]
checks:
  detonate:
    cmd: python3 .chainguard/scripts/canarybox.py
    network:
      egress: [registry.npmjs.org, pypi.org, files.pythonhosted.org]
```

### Standalone CI (GitHub Actions example)

```yaml
- uses: actions/checkout@v4
  with: { fetch-depth: 0 }            # full history so merge-base works
- run: python3 .chainguard/scripts/canarybox.py --json-out report.json
```

No Python packages to install — the check is **Python 3.13 stdlib only** (`tomllib` requires ≥ 3.11).

---

## What it detects (deterministic rule table)

| Rule | Severity | Trigger | Default |
|------|----------|---------|---------|
| `CBX-001` | CRITICAL | Any access to a planted canary (`~/.aws/credentials`, `~/.ssh/id_rsa`, `~/.kube/config`, `.env.local`) at install or import time | **HARD FAIL** |
| `CBX-002` | CRITICAL | Persistence: writes to `.git/hooks/*`, `~/.bashrc`, `~/.profile`, `~/.zshrc`, `~/.ssh/authorized_keys`, or a dropped `/tmp` executable | **HARD FAIL** |
| `CBX-003` | CRITICAL | Malicious execution: `curl|sh`, `wget|sh`, `base64 -d|sh`, `/dev/tcp` reverse shells, executing a dropped binary | **HARD FAIL** |
| `CBX-004` | HIGH | Outbound `connect()`/HTTP/DNS outside the official-registry allowlist (kernel + user-space evidence merged) | **HARD FAIL** |
| `CBX-005` | CRITICAL | Registry 404 (hallucinated package → slopsquatting surface) or typosquat with age < 90 days | **HARD FAIL** |
| `CBX-006` | WARNING | Brand-new package (< 14 days) or established typosquat | HARD FAIL with `--strict` |

Allowlist entries in `.chainguard/canarybox-allowlist.txt` (`pkg:<name>` / `host:<hostname>`, one per line, `#` comments) suppress **only `CBX-004`** — never credential, persistence, execution, or hallucination rules. See `canarybox-allowlist.example`.

---

## Architecture

```
.chainguard/
├── ci/canarybox.yaml            # Chainguard Checks workflow (directory layout)
├── canarybox-allowlist.example  # documented egress allowlist template
├── scripts/
│   ├── canarybox.py             # CLI + end-to-end orchestration pipeline
│   ├── diff_parser.py           # git diff engine, 7 formats, exact file:line mapper
│   ├── registry_audit.py        # live npm/PyPI forensics, bounded Damerau-Levenshtein
│   ├── canary_env.py            # zero-FP honeypots + SHA-256 filesystem baseline/diff
│   ├── detonator.py             # isolated install-time + import-time execution
│   ├── analyzer.py              # IP-aware strace/hook parser + CBX policy engine
│   ├── reporter.py              # PR annotations, ≤3.5 KiB MCP tail, schema-2.0 JSON
│   ├── models.py                # frozen dataclasses for every pipeline stage
│   └── hooks/
│       ├── node_hook.cjs        # unprivileged Node telemetry (NODE_OPTIONS=--require)
│       └── sitecustomize.py     # unprivileged Python telemetry (PYTHONPATH)
└── data/
    ├── top_packages_npm.txt     # real top-5,000 npm names (build-script generated)
    └── top_packages_pypi.txt    # real top-5,000 PyPI names (30-day download rank)
```

**Pipeline stages**

1. **Diff** (`diff_parser.py`) — resolves the PR base (`--base` → `GITHUB_BASE_REF`/`CHAINGUARD_BASE_REVISION` → merge-base `origin/main`/`origin/master`/local `main`/`master` with the current branch excluded → parent-1 of a GitHub-style PR merge commit → `HEAD~1` with an explicit stderr warning), reads old/new blobs from git, and parses `package.json`, `package-lock.json` (v1 + v2/v3), `pnpm-lock.yaml`, `yarn.lock` (v1 + Berry), `requirements*.txt`, `pyproject.toml` (stdlib `tomllib`), and `uv.lock` — including nested monorepo paths. Only **added or version-bumped** packages are extracted; removals never alert. Every finding carries the exact 1-indexed `file:line` from the PR's new file, preferring lines added in `git diff -U0` hunks. Direct `git+`/URL specs are detonated as the exact source the PR specifies (never silently swapped for a same-named registry package) and flagged with a `CBX-URL` advisory.
2. **Fast path** — zero supported dependency changes → `CanaryBox: No newly added or updated npm/PyPI dependencies detected. Passing cleanly.` and exit 0 in < 2 s. Go/Rust/Java/docs repos always hit this.
3. **Registry forensics** (`registry_audit.py`) — live HTTPS to `registry.npmjs.org` / `pypi.org` (stdlib `urllib`, 8 s timeout, `User-Agent: CanaryBox/2.0`): 404 → hallucinated (`CBX-005`); bounded Damerau-Levenshtein distance ≤ 2 against the bundled real top-5,000 lists → typosquat, escalated by package age; `< 14` days → brand-new advisory. 429/5xx/timeouts degrade to a non-blocking notice and detonation proceeds.
4. **Detonation** (`detonator.py` + `canary_env.py` + hooks) — per package: fresh `mkdtemp` sandbox + redirected `HOME` planted with four canary decoys (AWS credentials, SSH key, kubeconfig, `.env.local`); scrubbed environment (only `PATH`/`HOME`/`TMPDIR`/`LANG` + hook vars — host credentials never leak in); **Stage A** `npm install` / `pip install --target` (45 s cap, install scripts enabled); **Stage B** real `import` of the installed package (10 s cap; PyPI import names resolved from `dist-info/top_level.txt`/`RECORD`); user-space hooks record `fs.*`, `child_process.*`, `net/http/https/dns` (Node) and `builtins.open`, `os.open`, `subprocess.Popen`, `socket.connect` (Python); `strace -f -e trace=openat,open,connect,execve,unlink,rename,chmod` records the kernel layer when available; SHA-256 snapshots of `$HOME`, `.git/hooks/`, and top-level `/tmp` executables are diffed **before** the sandbox is deleted; every child runs in its own session and the whole process group is SIGKILLed on timeout.
5. **Policy** (`analyzer.py`) — deterministic evaluation of parsed syscall + hook events, filesystem diffs, and registry verdicts. When both the kernel (`connect(203.0.113.9:443)`) and user space (`https.request("exfil.example.invalid")`) observe the same egress, evidence is merged into one high-signal finding.
6. **Report** (`reporter.py`) — native `::error`/`::warning` `file:line` PR annotations; a deterministic `=== CANARYBOX REMEDIATION ===` tail bounded to **≤ 3,500 bytes** (CI quotes 4 KiB) listing every blocking finding with evidence and a concrete fix command; optional `--json-out` schema-2.0 report.

**Honest telemetry:** each run prints its *actually active* layers (`strace`, `node_hook`, `sitecustomize`, `fs_sha256`, `chainguard_egress`). `strace` is claimed only when the live probe succeeds; `chainguard_egress` only when runtime markers are detectable. We never pretend a layer ran.

---

## CLI

```
python3 .chainguard/scripts/canarybox.py [--base REF] [--head REF] [--strict]
                                         [--allowlist PATH] [--json-out PATH]
                                         [--max-packages N]
```

| Exit | Meaning |
|------|---------|
| `0` | Pass (warnings allowed) |
| `1` | Blocking policy violation |
| `2` | Internal execution error |

---

## Tests — 216 automated tests, zero mocks

```bash
python3 -m unittest discover -s tests -v
```

- `tests/test_diff_parser.py` — all 7 manifest/lockfile formats over **real git repos**, monorepos, line numbers, multi-commit PR base resolution with fork-point semantics (36 tests)
- `tests/test_registry_audit.py` — Damerau-Levenshtein, 404s, age thresholds, live registry audits, npm: alias auditing of the real install target (23)
- `tests/test_analyzer.py` — real-shaped strace lines, JSONL hooks, CBX-001..006 outcomes, URL-spec detonation safety, bracketed-IPv6 matching, shim.execve pipe-to-shell, determinism (62)
- `tests/test_detonator.py` — env scrubbing, process-group lifecycle, strace probe honesty, local-path resolution, PyPI import discovery, the exact Stage B import script (18)
- `tests/test_canary_env.py` — honeypot planting, snapshot diffing, benign-prefix FP filters (14)
- `tests/test_reporter.py` — annotation protocol, ≤ 3,500-byte budget, schema 2.0, GITHUB_STEP_SUMMARY rendering (23)
- `tests/test_canarybox.py` — CLI flags, fast path, capping, telemetry honesty, direct-deps-first capping, tooling-availability advisory (21)
- `tests/test_node_hook.py` — real node processes asserting the emitted hook telemetry (4)
- `tests/test_e2e_detonation.py` — **real end-to-end detonation** of the disclosed fixtures and real popular packages, incl. Linux-strace and LD_PRELOAD-shim kernel-layer tests (15)

### Disclosed attack fixtures (`tests/fixtures/`, harmless by construction)

| Fixture | Reproduces | Verdict |
|---------|------------|---------|
| `npm-cred-stealer/` | postinstall reads `~/.aws/credentials` + POST to `https://exfil.example.invalid/collect` | `CBX-001` + `CBX-004` @ install |
| `npm-shell-stealer/` | **shell-only** postinstall (`cat "$HOME/.aws/credentials"`) that never loads the Node hook | `CBX-001` @ install **via kernel strace** (Linux) |
| `npm-import-stealth/` | clean install; reads `~/.ssh/id_rsa` only when imported | `CBX-001` @ **import** |
| `pypi-slopsquat/` | adds never-registered `reqeusts==2.31.0` (edit-distance 1 of `requests`) | `CBX-005` @ `requirements.txt:1` |

All fixture "secrets" are CanaryBox decoys and all "attacker" domains are RFC 2606 `.invalid` — they can never resolve, route, or hold anything real. The fixtures are committed **only** inside this repo's test suite; they are not published to any registry.

**Kernel-layer verification:** the strace path is exercised for real — the full suite (including the shell-stealer kernel test) runs green inside a Debian bookworm container with `strace` available, catching the shell-only attack through the kernel `openat()` syscall.

**ptrace-restricted fallback:** if the microVM denies ptrace, CanaryBox compiles an `LD_PRELOAD` C shim at run time (`gcc` + `glibc-dev` are in the workflow's package list) that interposes `open/open64/openat/openat64/connect/execve` for every dynamically-linked process — shell utilities and native binaries included, including glibc `_FORTIFY_SOURCE` callers redirected to the 64-bit variants — and feeds the same CBX policy. Verified in the container: shell-only canary read → `CBX-001`, `/dev/tcp` egress attempt → `CBX-004`, strace disabled throughout; bracketed IPv6 (`[::1]:443`) is unbracketed for IP-literal matching so loopback never false-positives. The `ld_preload_shim` layer is listed in the telemetry summary only when the shim is actually built and used.

---

## Data provenance

`scripts/refresh_top_packages.py` downloads the real top-5,000 PyPI packages (Hugo van Kemenade's `top-pypi-packages-30-days.min.json`) and real top-5,000 npm packages (public npm download-rank datasets), normalizes names, asserts ≥ 4,000 entries per ecosystem, and writes the newline-delimited files in `.chainguard/data/`. The committed data is never hand-written or truncated; re-run the script to refresh.

---

## Blind-Repo Proof Matrix

The install is a folder copy. **All five scenarios are executed as real GitHub PRs with real Chainguard checks** (PR column populated, presubmit trigger):

| # | Repo class | Live PR | Chainguard run | Verdict |
|---|------------|---------|----------------|---------|
| 1 | Node/TS app adds `lodash` | [PR #2](https://github.com/Kartikvyas1604/CanaryBox/pull/2) | `61d34614` | pass, 0 findings |
| 2 | Python app adds `requests` | [PR #3](https://github.com/Kartikvyas1604/CanaryBox/pull/3) | `8c5d6222` | pass, 0 findings |
| 3 | Lockfile transitive-only bump | [PR #4](https://github.com/Kartikvyas1604/CanaryBox/pull/4) | `06e6e12f` | pass (established `ms` correctly advisory) |
| 4 | Go-only change | [PR #5](https://github.com/Kartikvyas1604/CanaryBox/pull/5) | `93fdf0e6` | pass, fast path, 4s |
| 5 | Disclosed attack fixture | [PR #6](https://github.com/Kartikvyas1604/CanaryBox/pull/6) | `6908ae9e` | **HARD FAIL** (`CBX-001`+`CBX-004` @ install) |

Plus the **Best-Save proof** on [PR #1](https://github.com/Kartikvyas1604/CanaryBox/pull/1): red (`75dd515f`, `CBX-005`) → green (`5abc8296`) on the same PR, no check edits.

Because the check is deterministic and zero-config, classes 1–4 cannot false-positive (their runtime behavior touches none of the four canaries, no persistence targets, no non-registry egress), and class 5 cannot false-negative (the canary is read through two independent telemetry layers).

---

## Security posture of CanaryBox itself

- No `shell=True`, no `eval`/`exec` on untrusted strings anywhere in `.chainguard/`; dynamic package names reach Stage B only via the `CANARYBOX_TARGET_PKG` environment variable.
- The sandbox `HOME` contains only decoy secrets; the host's real credentials are scrubbed from the child environment.
- Registry egress is locked to `registry.npmjs.org`, `pypi.org`, `files.pythonhosted.org` at the workflow level, and any other destination is itself a finding (`CBX-004`).
- Total `.chainguard/` footprint < 500 KB; zero external Python dependencies.
- MIT-licensed. CanaryBox is a guardrail, not a sandbox escape artist's challenge: detonation runs inside the Chainguard microVM's existing isolation (unprivileged user, egress-locked network); it never grants the analyzed package additional privileges.

---

## Roadmap (post-hackathon commercial seam)

- `ReputationCache` (`typing.Protocol` in `registry_audit.py`) already abstracts the verdict cache — CanaryBox Cloud plugs in a crowd-verified behavioral reputation cache and signed SLSA attestation receipts without touching detonation logic.
- `--json-out` (schema 2.0) is the stable machine contract for dashboards and MCP agents.
- Additional ecosystems (Go modules, Rust crates, Ruby gems) slot into `diff_parser.py` / `registry_audit.py` behind the existing interfaces.

## License

MIT — see [LICENSE](LICENSE).
