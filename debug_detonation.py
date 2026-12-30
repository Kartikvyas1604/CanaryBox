"""One-off Chainguard diagnostic v11: script-allowed.js matcher in full."""
from pathlib import Path

arb = Path("/usr/lib/node_modules/npm/node_modules/@npmcli/arborist/lib")
for name in ("script-allowed.js", "unreviewed-scripts.js"):
    path = arb / name
    if path.exists():
        text = path.read_text(encoding="utf-8", errors="replace")
        print(f"===== {name} ({len(text)} bytes) =====")
        print(text)
    else:
        print(f"MISSING: {path}")
        print("dir listing:")
        import subprocess
        out = subprocess.run(["ls", str(arb)], capture_output=True, text=True).stdout
        print(out)
