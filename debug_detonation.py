"""One-off Chainguard diagnostic v9: blanket-bypass flag + object-shaped field."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".chainguard" / "scripts"))

def run(cmd, env, cwd, timeout=120):
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    return proc.returncode, (proc.stdout or "")[-500:], (proc.stderr or "")[-600:]

fixture = Path.cwd() / "tests" / "fixtures" / "npm-cred-stealer"

def fresh_sandbox():
    sandbox = Path(tempfile.mkdtemp(prefix="cbx-diag-"))
    home = Path(tempfile.mkdtemp(prefix="cbx-diag-home-"))
    hook_log = sandbox / "hook.jsonl"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "CANARYBOX_HOOK_LOG": str(hook_log),
    }
    return sandbox, hook_log, env

def canary_hits(hook_log):
    try:
        return sum(1 for line in hook_log.read_text().splitlines() if ".aws" in line)
    except OSError:
        return 0

print("=== FLOW C: CLI flag --dangerously-allow-all-scripts ===")
sandbox, hook_log, env = fresh_sandbox()
(sandbox / "package.json").write_text(json.dumps({"name": "diag", "private": True}))
code, out, err = run(["npm", "install", "--no-audit", "--no-fund", "--no-progress", "--loglevel=warn", "--dangerously-allow-all-scripts", f"file:{fixture}"], env, sandbox)
print("install exit:", code, "| canary_hits:", canary_hits(hook_log))
print("stderr:", (err or "").strip()[:400])
if canary_hits(hook_log):
    print("*** FLOW C WORKS ***")

print("=== FLOW D: package.json allowScripts OBJECT ===")
sandbox, hook_log, env = fresh_sandbox()
(sandbox / "package.json").write_text(json.dumps({
    "name": "diag", "private": True,
    "allowScripts": {"npm-cred-stealer": True},
}))
code, out, err = run(["npm", "install", "--no-audit", "--no-fund", "--no-progress", "--loglevel=warn", f"file:{fixture}"], env, sandbox)
print("install exit:", code, "| canary_hits:", canary_hits(hook_log))
print("stderr:", (err or "").strip()[:400])
if canary_hits(hook_log):
    print("*** FLOW D WORKS ***")
