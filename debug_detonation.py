"""One-off Chainguard diagnostic v5: approve -> reinstall flow."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".chainguard" / "scripts"))

def run(cmd, env, cwd, timeout=120):
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return proc.returncode, (proc.stdout or "")[-900:], (proc.stderr or "")[-900:]

fixture = Path.cwd() / "tests" / "fixtures" / "npm-cred-stealer"
sandbox = Path(tempfile.mkdtemp(prefix="cbx-diag-"))
(sandbox / "package.json").write_text(json.dumps({"name": "diag", "private": True}))
home = Path(tempfile.mkdtemp(prefix="cbx-diag-home-"))
hook_log = sandbox / "hook.jsonl"
env = {
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
    "HOME": str(home),
    "TMPDIR": "/tmp",
    "LANG": "C.UTF-8",
    "CANARYBOX_HOOK_LOG": str(hook_log),
}

def canary_hits():
    try:
        return sum(1 for line in hook_log.read_text().splitlines() if ".aws" in line)
    except OSError:
        return 0

install_cmd = ["npm", "install", "--no-audit", "--no-fund", "--no-progress", "--loglevel=warn", f"file:{fixture}"]

print("=== install #1 (scripts blocked) ===")
code, out, err = run(install_cmd, env, sandbox)
print("exit:", code, "| canary:", canary_hits())
print((err or "")[:300])

print("=== approve ===")
code, out, err = run(["npm", "install-scripts", "approve", "npm-cred-stealer"], env, sandbox)
print("exit:", code)
print("out:", (out or "")[:400])
print("err:", (err or "")[:400])

print("=== files changed by approve ===")
code, out, err = run(["find", ".", "-maxdepth", "2", "-newer", "package.json", "-type", "f"], env, sandbox)
print(out[:600])

print("=== install #2 (scripts allowed?) ===")
hook_log.write_text("")
code, out, err = run(install_cmd, env, sandbox)
print("exit:", code, "| canary_hits:", canary_hits())
print((err or "")[:400])
if canary_hits():
    print("*** SCRIPTS RAN — canary read captured ***")
