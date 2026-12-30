"""One-off Chainguard diagnostic v12: matchFileOrDir + resolvedSourceSpecs."""
from pathlib import Path

arb = Path("/usr/lib/node_modules/npm/node_modules/@npmcli/arborist/lib")
text = (arb / "script-allowed.js").read_text(encoding="utf-8", errors="replace")
lines = text.splitlines()
start = next(i for i, l in enumerate(lines) if "matchFileOrDir" in l and "const" in l)
print("\n".join(lines[start:start+60]))
print("===== resolvedSourceSpecs =====")
start2 = next(i for i, l in enumerate(lines) if "resolvedSourceSpecs" in l and "const" in l)
print("\n".join(lines[start2:start2+40]))
