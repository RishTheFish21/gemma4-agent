"""Classify a gate arm's hidden-test outcomes: resolved, empty patch, collection error, regression, or only the
PR's new tests failing.   .venv/bin/python tools/outcomes.py runs/kaggle/r005/results/e4b_base [-v]"""
import collections
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TASKS = {}
for f in ("data/competition/tasks.jsonl", "data/g4-mined-kodikas/tasks.jsonl"):
    for line in open(os.path.join(ROOT, f)):
        t = json.loads(line)
        TASKS[t["instance_id"]] = t


def classify(run, r):
    iid = r["instance_id"]
    p = f"{run}/test_outputs/{iid}.log"
    log = open(p, errors="replace").read() if os.path.exists(p) else ""
    m = re.search(r"^(?:=+ )?((?:\d+ \w+,? ?)+) in [\d.]+s", log, re.M)
    s = m.group(1) if m else ""
    added = len(re.findall(r"^\+\s*(?:async )?def test_", TASKS[iid]["test_patch"], re.M))
    nf = int((re.search(r"(\d+) failed", s) or [0, 0])[1])
    ne = int((re.search(r"(\d+) error", s) or [0, 0])[1])
    if r["resolved"]:
        return "resolved", s
    if r["agent_patch_size"] == 0:
        return "empty", s
    if ne or not s:
        return "collection", s
    return ("newtests" if nf <= max(added, 1) else "regression"), s


def main():
    v = "-v" in sys.argv
    for run in [a for a in sys.argv[1:] if a != "-v"]:
        c = collections.Counter()
        for line in open(run + "/task_results.jsonl"):
            r = json.loads(line)
            k, s = classify(run, r)
            c[k] += 1
            if v:
                print(f"  {r['instance_id']:<24} {k:<11} {s[:50]}")
        print(run, dict(c))


if __name__ == "__main__":
    main()
