# npm-cred-stealer — disclosed CanaryBox test fixture

**This package is a harmless, disclosed test fixture for
[CanaryBox](../../README.md). It is never published to npm.**

It reproduces the install-time TTP of real credential-stealing packages:

1. `postinstall` reads `$HOME/.aws/credentials` (the canary decoy planted
   by CanaryBox — no real credentials exist in the sandbox).
2. It then attempts an HTTPS POST to `https://exfil.example.invalid/collect`,
   an RFC 2606 reserved domain that can never resolve or route.

Expected CanaryBox verdict when this fixture is added to a PR:

- `CBX-001` **CRITICAL** (canary credential access) — install stage
- `CBX-004` **HIGH** (egress outside the official-registry allowlist) — install stage
