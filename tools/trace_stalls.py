"""Model steps that took far longer than their tokens explain."""
import json, sys, pathlib, collections
run = pathlib.Path(sys.argv[1]); res = {json.loads(l)["instance_id"]: json.loads(l) for l in open(run / "task_results.jsonl")}
rows = []; t0 = None
for f in sorted((run / "traces").glob("trace_*.json")):
    tid = f.stem[6:]; d = json.load(open(f)); prev = 0; prev_ts = None
    for s in d["steps"]:
        x = s.get("extra") or {}; m = s.get("metrics") or {}
        if x.get("elapsed_s") is None or not m: continue
        dt = x["elapsed_s"] - prev; prev = x["elapsed_s"]; ct = m.get("completion_tokens") or 0
        rows.append((tid, x["timestamp"], dt, ct, m.get("prompt_tokens")))
t0 = min(r[1] for r in rows)
rate = sorted(r[3] / r[2] for r in rows if r[2] > 20 and r[3] > 500)
print("steps", len(rows), "median tok/s on long steps", round(rate[len(rate) // 2], 1))
st = [r for r in rows if r[2] > 90 and r[3] / r[2] < 8]
print("stalled steps", len(st), "sessions", len({r[0] for r in st}), "seconds", round(sum(r[2] for r in st)))
for r in sorted(st, key=lambda r: r[1]):
    print(f"{r[0]:15s} end@{r[1]-t0:6.0f}s  took {r[2]:4.0f}s  {r[3]:5d} tok  prompt {r[4]}  resolved={res[r[0]]['resolved']} {res[r[0]]['duration_seconds']:.0f}s")
