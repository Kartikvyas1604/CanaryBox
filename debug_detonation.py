"""One-off Chainguard diagnostic v4: npmrc variants + approval inspection."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".chainguard" / "scripts"))

def run(cmd, env, cwd, timeout=90):
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout or "")[-900:], (proc.stderr or "")[-900:]

print("=== npm install-scripts ls (approval store shape) ===")
code, out, err = run(["npm", "install-scripts", "ls"], dict(os.environ), Path.cwd())
print("exit:", code)
print(out[-600:])
print(err[-300:])

print("=== npm help install-scripts ===")
code, out, err = run(["npm", "help", "install-scripts"], dict(os.environ), Path.cwd())
print((out or err)[-1200:])

fixture = Path.cwd() / "tests" / "fixtures" / "npm-cred-stealer"
sandbox = Path(tempfile.mkdtemp(prefix="cbx-diag-"))
(sandbox / "package.json").write_text(json.dumps({"name": "diag", "private": True}))
home = Path(tempfile.mkdtemp(prefix="cbx-diag-home-"))
hook_log = sandbox / "hook.jsonl"
base_env = {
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
attempts = [
    ("npmrc-kebab-name", "allow-scripts=npm-cred-stealer\n"),
    ("npmrc-kebab-star", "allow-scripts=*\n"),
    ("npmrc-camel-name", "allowScripts=npm-cred-stealer\n"),
    ("npmrc-true-name", "allow-scripts=true\n"),
]
for name, npmrc in attempts:
    hook_log.write_text("")
    (sandbox / ".npmrc").write_text(npmrc)
    code, out, err = run(install_cmd, base_env, sandbox)
    hits = canary_hits()
    print(f"=== ATTEMPT {name}: exit={code} canary_hits={hits}")
    if err:
        print(f"  stderr: {err.strip()[:350]!r}")
    if hits:
        print("  *** SCRIPTS RAN ***")
