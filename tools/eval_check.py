"""Run check.py over every non-empty patch of a gate arm and compare its verdict with what the hidden tests said.
   .venv/bin/python tools/eval_check.py <gold_check.jsonl> <run results dir> <scratch dir> [python with pytest]"""
import collections, json, os, re, subprocess, sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
gold, run, scratch = sys.argv[1:4]
py = sys.argv[4] if len(sys.argv) > 4 else os.path.join(HERE, ".venv/bin/python")

def summ(text):
    m = re.findall(r"^(?:=+ )?((?:\d+ \w+,? ?)+) in [\d.]+s", text, re.M)
    s = m[-1] if m else ""
    g = lambda w: int((re.search(rf"(\d+) {w}", s) or [0, 0])[1])
    return {"failed": g("failed"), "passed": g("passed"), "error": g("error"), "raw": s}

empty = {}
for line in open(gold):
    r = json.loads(line)
    if r["kind"] == "empty":
        empty[r["instance_id"]] = summ(r["tail"])
table = collections.Counter()
for line in open(run + "/task_results.jsonl"):
    r = json.loads(line)
    iid = r["instance_id"]
    if r["agent_patch_size"] == 0:
        continue
    p = f"{run}/test_outputs/{iid}.log"
    a = summ(open(p, errors="replace").read() if os.path.exists(p) else "")
    e = empty.get(iid, {"failed": 0, "passed": 0, "error": 0})
    truth = "resolved" if r["resolved"] else "worse" if (a["error"] > e["error"] or (a["passed"] < e["passed"] and
            a["failed"] + a["error"] > e["failed"] + e["error"])) else "no-effect"
    env = dict(os.environ, CHECK_PYTHON=py)
    out = subprocess.run([os.path.join(HERE, "tools/try_check.sh"), iid, run, scratch], capture_output=True,
                         text=True, env=env, timeout=300).stdout
    kinds = sorted(set(re.findall(r"^PROBLEM: (?:\S+ line \d+: )?(SyntaxError|the name|`import|your change breaks|only doc|you have not)", out, re.M)))
    verdict = "PROBLEM" if kinds else "note" if "NOTE: you added" in out else "ok"
    tests = "ran" if re.search(r"^Tests: \d+", out, re.M) or "your change breaks" in out else "no-tests" if "no existing test file" in out else "could-not-run" if "could not run" in out else "-"
    table[(truth, verdict)] += 1
    print(f"{iid:<22} truth={truth:<10} check={verdict:<8} tests={tests:<13} {kinds}")
print(dict(sorted(table.items())))
