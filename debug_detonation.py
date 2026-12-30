"""One-off Chainguard diagnostic v10: matcher sources + file-dep key semantics."""
from pathlib import Path

arb = Path("/usr/lib/node_modules/npm/node_modules/@npmcli/arborist/lib")
resolver = Path("/usr/lib/node_modules/npm/lib/utils/resolve-allow-scripts.js")

src = resolver.read_text(encoding="utf-8", errors="replace")
lines = src.splitlines()
print("===== resolve-allow-scripts.js lines 70+ =====")
print("\n".join(lines[70:]))

sa = arb / "script-allowed.js"
if sa.exists():
    text = sa.read_text(encoding="utf-8", errors="replace")
    print(f"===== script-allowed.js ({len(text)} bytes) =====")
    print("\n".join(text.splitlines()[:60]))
    print("...")
    # find matchFileOrDir and file-dep handling
    for i, line in enumerate(text.splitlines()):
        if "file" in line.lower() and ("match" in line.lower() or "key" in line.lower() or "policy" in line.lower()):
            print(f"L{i}: {line}")
else:
    print("script-allowed.js not found at", sa)
