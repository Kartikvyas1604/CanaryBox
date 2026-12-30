"""One-off Chainguard diagnostic v6: pre-approve and wipe-reinstall flows."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".chainguard" / "scripts"))

def run(cmd, env, cwd, timeout=120):
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return proc.returncode, (proc.stdout or "")[-500:], (proc.stderr or "")[-500:]

fixture = Path.cwd() / "tests" / "fixtures" / "npm-cred-stealer"
install_cmd = ["npm", "install", "--no-audit", "--no-fund", "--no-progress", "--loglevel=warn", f"file:{fixture}"]

def fresh_sandbox():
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
    return sandbox, home, hook_log, env

def canary_hits(hook_log):
    try:
        return sum(1 for line in hook_log.read_text().splitlines() if ".aws" in line)
    except OSError:
        return 0

print("=== FLOW A: pre-approve BEFORE first install ===")
sandbox, home, hook_log, env = fresh_sandbox()
code, out, err = run(["npm", "install-scripts", "approve", "npm-cred-stealer"], env, sandbox)
print("approve exit:", code, "|", (out or err).strip()[:200])
code, out, err = run(install_cmd, env, sandbox)
print("install exit:", code, "| canary_hits:", canary_hits(hook_log), "| stderr:", (err or "").strip()[:200])
if canary_hits(hook_log):
    print("*** FLOW A WORKS: scripts ran on first install ***")

print("=== FLOW B: install -> approve -> wipe -> reinstall ===")
sandbox, home, hook_log, env = fresh_sandbox()
code, out, err = run(install_cmd, env, sandbox)
print("install#1 exit:", code, "| canary:", canary_hits(hook_log))
code, out, err = run(["npm", "install-scripts", "approve", "npm-cred-stealer"], env, sandbox)
print("approve exit:", code)
shutil.rmtree(sandbox / "node_modules", ignore_errors=True)
lock = sandbox / "package-lock.json"
if lock.exists():
    lock.unlink()
hook_log.write_text("")
code, out, err = run(install_cmd, env, sandbox)
print("install#2 exit:", code, "| canary_hits:", canary_hits(hook_log), "| stderr:", (err or "").strip()[:200])
if canary_hits(hook_log):
    print("*** FLOW B WORKS: scripts ran after wipe-reinstall ***")
