"""Offline check of the localizer (bundle_src/locate/locate.py) against gold patches. CPU only.

    .venv/bin/python tools/eval_locate.py [--set public|mined|all] [--only gradable] [-v]

For each task: the gold files are the non-test .py files the gold patch touches, the gold lines are its hunks'
old-side ranges. Reports how often a gold file is in the top 1/3/6 files, and how often one of the first k
symbols overlaps a gold hunk. Needs the snapshots extracted to data/extracted/<instance_id>/.
"""
import argparse
import importlib.util
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("locate", ROOT / "bundle_src/locate/locate.py")
loc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(loc)


def gold(patch):
    files, cur = {}, None
    for line in patch.splitlines():
        m = re.match(r"\+\+\+ b/(\S+)", line)
        if m:
            cur = m.group(1)
            continue
        m = re.match(r"@@ -(\d+)(?:,(\d+))? ", line)
        if m and cur and cur.endswith(".py") and not loc.TEST_RE.search(cur):
            a, n = int(m.group(1)), int(m.group(2) or 1)
            files.setdefault(cur, []).append((a + 3 if n > 6 else a, a + max(n - 4, 0) if n > 6 else a + n))
    return files


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="all")
    ap.add_argument("--only", default=None)
    ap.add_argument("-v", action="store_true")
    a = ap.parse_args()
    tasks = []
    if a.set in ("public", "all"):
        tasks += [json.loads(l) for l in open(ROOT / "data/competition/tasks.jsonl")]
    if a.set in ("mined", "all"):
        tasks += [json.loads(l) for l in open(ROOT / "data/g4-mined-kodikas/tasks.jsonl")]
    if a.only == "gradable":
        keep = set()
        for g in ("g003", "g004", "g002"):
            p = ROOT / f"runs/kaggle/{g}/gold/gold_check.jsonl"
            if p.is_file():
                rows = [json.loads(l) for l in open(p) if l.strip()]
                ok = {r["instance_id"] for r in rows if r["kind"] == "gold" and r["resolved"]}
                keep |= ok & {r["instance_id"] for r in rows if r["kind"] == "empty" and not r["resolved"]}
        tasks = [t for t in tasks if t["instance_id"] in keep]
    n = 0
    hits = {k: 0 for k in ("f1", "f3", "f6", "s3", "s6", "s10", "allf6")}
    secs = []
    for t in tasks:
        d = ROOT / "data/extracted" / t["instance_id"]
        g = gold(t["patch"])
        if not d.is_dir() or not g:
            continue
        loc.ROOT = str(d)
        loc.T0 = time.time()
        issue = t["problem_statement"]
        files, ranked, by_file, forder, weights = loc.locate(issue, top=6)
        secs.append(time.time() - loc.T0)
        n += 1
        fr = next((i for i, p in enumerate(forder) if p in g), None)
        sr = None
        for i, e in enumerate(ranked[:10]):
            if e.path in g and any(e.start <= hi and lo <= e.end for lo, hi in g[e.path]):
                sr = i
                break
        hits["f1"] += fr is not None and fr < 1
        hits["f3"] += fr is not None and fr < 3
        hits["f6"] += fr is not None and fr < 6
        hits["allf6"] += all(p in forder for p in g)
        hits["s3"] += sr is not None and sr < 3
        hits["s6"] += sr is not None and sr < 6
        hits["s10"] += sr is not None
        if a.v:
            print(f"{t['instance_id']:<26} file_rank={fr if fr is None else fr + 1!s:<5} sym_rank={sr if sr is None else sr + 1!s:<5}"
                  f" gold={list(g)[:3]} | {issue.splitlines()[0][:70]!r}")
    print(f"tasks {n}: gold file in top1 {hits['f1']/n:.0%}, top3 {hits['f3']/n:.0%}, top6 {hits['f6']/n:.0%}; "
          f"all gold files in top6 {hits['allf6']/n:.0%}; gold hunk in top3 symbols {hits['s3']/n:.0%}, "
          f"top6 {hits['s6']/n:.0%}, top10 {hits['s10']/n:.0%}; median {sorted(secs)[len(secs)//2]:.1f}s, max {max(secs):.1f}s")


if __name__ == "__main__":
    main()
