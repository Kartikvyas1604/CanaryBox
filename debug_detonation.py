"""One-off Chainguard diagnostic: discover the npm install-scripts override."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".chainguard" / "scripts"))

def run(cmd, env, cwd, timeout=60):
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, (proc.stdout or "")[-800:], (proc.stderr or "")[-800:]

print("=== npm version / config ===")
env = {k: v for k, v in os.environ.items()}
code, out, err = run(["npm", "--version"], env, Path.cwd())
print("npm --version:", out.strip(), err.strip())

code, out, err = run(["npm", "config", "list"], env, Path.cwd())
print("--- npm config list ---")
print(out[-1500:])

fixture = Path.cwd() / "tests" / "fixtures" / "npm-cred-stealer"
sandbox = Path(tempfile.mkdtemp(prefix="cbx-diag-"))
allow_field = None  # set per attempt below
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

attempts = [
    ("field-pkg-name", ["npm", "install", "--no-audit", "--no-fund", "--no-progress", "--loglevel=warn", f"file:{fixture}"], {"ALLOW_SCRIPTS_FIELD": "npm-cred-stealer"}),
    ("field-star", ["npm", "install", "--no-audit", "--no-fund", "--no-progress", "--loglevel=warn", f"file:{fixture}"], {"ALLOW_SCRIPTS_FIELD": "*"}),
]
for name, cmd, extra_env in attempts:
    field = extra_env.pop("ALLOW_SCRIPTS_FIELD", None)
    (sandbox / "package.json").write_text(json.dumps({
        "name": "diag", "private": True,
        **({"allowScripts": [field]} if field else {}),
    }))
    hook_log.write_text("")
    attempt_env = {**env, **extra_env}
    code, out, err = run(cmd, attempt_env, sandbox)
    hits = canary_hits()
    print(f"=== ATTEMPT {name}: exit={code} canary_hits={hits}")
    if err:
        print(f"  stderr: {err.strip()[:400]!r}")
    if hits:
        print(f"  *** SCRIPTS RAN — canary read captured ***")
