"""Unresolved sessions with a patch, against the gold fix: same files? how big?"""
import json, re, sys, pathlib
run = pathlib.Path(sys.argv[1])
tasks = {json.loads(l)["instance_id"]: json.loads(l) for l in open("data/competition/tasks.jsonl")}
SUPPORT = ("inline_snapshot.py", "dirty_equals.py", "starlette/", "python_multipart/", "multipart/", "ujson.py", "orjson.py")
def files(p):
    return [f for f in re.findall(r"^\+\+\+ b/(\S+)", p, re.M) if not f.startswith(SUPPORT)]
def added(p, only=None):
    n, cur = 0, None
    for l in p.splitlines():
        m = re.match(r"\+\+\+ b/(\S+)", l)
        if m: cur = m.group(1); continue
        if cur and cur.startswith(SUPPORT): continue
        if l.startswith("+") and not l.startswith("+++"): n += 1
    return n
for l in open(run / "task_results.jsonl"):
    r = json.loads(l)
    if r["resolved"]: continue
    i = r["instance_id"]; g = tasks[i]["patch"]
    pp = run / "patches" / f"{i}.patch"
    if not pp.exists():
        c = list((run / "patches").glob(f"*{i}*")); pp = c[0] if c else None
    a = pp.read_text() if pp else ""
    gf, af = set(files(g)), set(files(a))
    tag = "none" if not af else ("same" if af == gf else ("part" if af & gf else "other"))
    print(f"{i:16s} gold +{added(g):3d} in {len(gf)}  agent +{added(a):3d} in {len(af)}  files={tag:5s} calls={r['tool_calls']:2d} {r['duration_seconds']:.0f}s {(r.get('error') or '')[:30]}")
