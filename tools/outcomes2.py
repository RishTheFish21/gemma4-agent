"""Compare each failed non-empty patch's hidden-test summary with the empty patch's (from a gold run):
did the agent's patch make things worse than doing nothing?
   .venv/bin/python tools/outcomes2.py runs/kaggle/g003/gold/gold_check.jsonl runs/kaggle/r005/results/e4b_base [-v]"""
import collections, json, os, re, sys

def summ(text):
    m = re.findall(r"^(?:=+ )?((?:\d+ \w+,? ?)+) in [\d.]+s", text, re.M)
    s = m[-1] if m else ""
    g = lambda w: int((re.search(rf"(\d+) {w}", s) or [0, 0])[1])
    return {"failed": g("failed"), "passed": g("passed"), "error": g("error"), "raw": s}

v = "-v" in sys.argv
args = [a for a in sys.argv[1:] if a != "-v"]
empty = {}
for line in open(args[0]):
    r = json.loads(line)
    if r["kind"] == "empty":
        empty[r["instance_id"]] = summ(r["tail"])
for run in args[1:]:
    c = collections.Counter()
    for line in open(run + "/task_results.jsonl"):
        r = json.loads(line)
        iid = r["instance_id"]
        if r["resolved"]:
            c["resolved"] += 1; continue
        if r["agent_patch_size"] == 0:
            c["empty"] += 1; continue
        p = f"{run}/test_outputs/{iid}.log"
        a = summ(open(p, errors="replace").read() if os.path.exists(p) else "")
        e = empty.get(iid, {"failed": 0, "passed": 0, "error": 0, "raw": "?"})
        if not a["raw"]:
            k = "no-summary"
        elif a["error"] > e["error"]:
            k = "worse:new-collection-error"
        elif a["passed"] < e["passed"] and a["failed"] + a["error"] > e["failed"] + e["error"]:
            k = "worse:broke-passing-tests"
        elif a["error"] and a["error"] == e["error"]:
            k = "same:collection-error-as-empty"
        elif a["passed"] > e["passed"]:
            k = "partial:some-new-pass"
        else:
            k = "same:as-empty"
        c[k] += 1
        if v:
            print(f"  {iid:<24} {k:<32} agent[{a['raw']}] empty[{e['raw']}]")
    print(run, json.dumps(dict(sorted(c.items())), indent=1))
