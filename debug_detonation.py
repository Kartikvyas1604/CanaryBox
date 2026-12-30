"""One-off Chainguard diagnostic: print real detonation internals."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / ".chainguard" / "scripts"))

from diff_parser import collect_package_changes, resolve_base_ref
from detonator import detonate_npm_package, probe_strace
from analyzer import parse_strace_file, parse_hook_file

repo = Path.cwd()
use_strace = probe_strace()
print(f"PROBE_STRACE={use_strace}")
base = resolve_base_ref(repo)
print(f"BASE={base}")
changes = collect_package_changes(repo, base, "HEAD")
print(f"SCANNED={[c.name for c in changes]}")
hooks = Path(__file__).resolve().parent / ".chainguard" / "scripts" / "hooks"
for change in changes:
    if change.ecosystem != "npm" or not change.is_local:
        print(f"SKIP {change.name} (ecosystem={change.ecosystem} local={change.is_local})")
        continue
    results = detonate_npm_package(change, repo, hooks, use_strace=use_strace)
    for r in results:
        print(f"=== {change.name} stage={r.stage} exit={r.exit_code} timeout={r.timed_out} strace={len(r.strace_events)} hooks={len(r.hook_events)}")
        print(f"STDERR={r.stderr_tail[:600]!r}")
        ops = {}
        for e in r.hook_events:
            ops[e["op"]] = ops.get(e["op"], 0) + 1
        print(f"HOOK_OPS={json.dumps(ops)}")
        calls = {}
        for e in r.strace_events:
            calls[e.get("call", "?")] = calls.get(e.get("call", "?"), 0) + 1
        print(f"STRACE_CALLS={json.dumps(calls)}")
        for e in list(r.hook_events)[:6]:
            print(f"HOOK_SAMPLE={e['op']} -> {e['target'][:120]}")
        aws = [e for e in r.hook_events if ".aws" in e.get("target", "")]
        print(f"CANARY_HITS_HOOK={len(aws)}")
        aws_s = [e for e in r.strace_events if ".aws" in e.get("path", "")]
        print(f"CANARY_HITS_STRACE={len(aws_s)}")
