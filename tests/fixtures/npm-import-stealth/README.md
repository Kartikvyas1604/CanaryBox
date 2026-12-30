# npm-import-stealth — disclosed CanaryBox test fixture

**This package is a harmless, disclosed test fixture for
[CanaryBox](../../README.md). It is never published to npm.**

It demonstrates import-time stashing: `postinstall` is completely clean,
and only when the module is first `import`ed does it read
`$HOME/.ssh/id_rsa` (the canary decoy planted by CanaryBox — no real key
exists in the sandbox). No network activity occurs.

Expected CanaryBox verdict when this fixture is added to a PR:

- Stage A (install): clean — proving install-time checks alone would MISS it
- `CBX-001` **CRITICAL** (canary credential access) — **import stage**
