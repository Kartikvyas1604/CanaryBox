"""One-off Chainguard diagnostic v7: read npm's allowScripts implementation."""
import os
import subprocess
from pathlib import Path

def run(cmd, timeout=60):
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return proc.returncode, (proc.stdout or ""), (proc.stderr or "")

code, out, err = run(["grep", "-rl", "allowScripts", "/usr/lib/node_modules/npm/lib", "/usr/lib/node_modules/npm/bin"])
print("=== files mentioning allowScripts ===")
print(out)

for f in out.split():
    code, out, err = run(["grep", "-n", "allowScripts", f])
    print(f"--- {f} ---")
    print("\n".join(out.splitlines()[:25]))

code, out, err = run(["grep", "-rn", "install-scripts", "/usr/lib/node_modules/npm/lib/commands"])
print("=== install-scripts command files ===")
print(out[:800])
