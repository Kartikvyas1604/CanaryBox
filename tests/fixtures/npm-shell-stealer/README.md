# npm-shell-stealer — disclosed CanaryBox test fixture

**This package is a harmless, disclosed test fixture for
[CanaryBox](../../README.md). It is never published to npm.**

It demonstrates the attack class that user-space hooks alone cannot
see: the `postinstall` is a plain **shell** command (`cat
"$HOME/.aws/credentials" > /dev/null`). The Node runtime hook never
loads for `cat`, so catching it requires kernel-level syscall tracing
(`strace openat`).

Expected CanaryBox verdict when this fixture is detonated on a
strace-capable host:

- `CBX-001` **CRITICAL** (canary credential access) — install stage,
  evidenced by the kernel `openat()` on the planted decoy.

Safety by construction: the only "credentials" are CanaryBox decoys and
no network activity occurs.
