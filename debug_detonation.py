"""One-off Chainguard diagnostic v8: dump the policy resolver/writer sources."""
from pathlib import Path
import subprocess

for name in ("resolve-allow-scripts.js", "check-allow-scripts.js", "allow-scripts-writer.js"):
    path = Path("/usr/lib/node_modules/npm/lib/utils") / name
    src = path.read_text(encoding="utf-8", errors="replace")
    print(f"===== {name} ({len(src)} bytes) =====")
    print("\n".join(src.splitlines()[:70]))
    print("...")
