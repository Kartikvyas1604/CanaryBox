# pypi-slopsquat — disclosed CanaryBox test fixture

**This is a harmless, disclosed test fixture for
[CanaryBox](../../README.md). The package `reqeusts` is intentionally
NOT a real PyPI project: the name is an edit-distance-1 typo of
`requests` that has never been registered, so adding it to a PR
reproduces the AI-slopsquatting target surface without detonating any
third-party code.**

`requirements.txt` contains a single line:

```
reqeusts==2.31.0
```

Expected CanaryBox verdict when a PR adds this line:

- `CBX-005` **CRITICAL / HARD FAIL** (`HALLUCINATED_PACKAGE`: HTTPS GET
  `pypi.org/pypi/reqeusts/json` returns 404) with the exact
  `requirements.txt:<line>` annotation.
