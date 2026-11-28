"""Paired comparison of two gate-run arms on the same tasks.

    .venv/bin/kaggle kernels output rishadsy/g4-gate -p runs/kaggle/r001
    .venv/bin/python -I tools/compare_runs.py runs/kaggle/r001/results/e4b_base runs/kaggle/r001/results/e4b_think4k

Prints solves for each arm, the discordant split (tasks only one arm solved) with an exact McNemar p-value,
and time and tool use. Durations matter: the scorer caps E4B at the bundle's max_time_minutes running
sequentially, so an arm that only wins by using the gate's stretched time won't win on the scorer.
"""
from __future__ import annotations

import json
import statistics
import sys
from math import comb
from pathlib import Path


def load(d: Path) -> dict[str, dict]:
    rows = {}
    for line in (d / "task_results.jsonl").read_text().splitlines():
        if line.strip():
            r = json.loads(line)
            rows[r["instance_id"]] = r
    return rows


def mcnemar_exact(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n)


def describe(name: str, rows: dict[str, dict], ids: list[str]) -> None:
    dur = [rows[i].get("duration_seconds") or 0 for i in ids]
    calls = [rows[i].get("tool_calls") or 0 for i in ids]
    solved = sum(bool(rows[i].get("resolved")) for i in ids)
    empty = sum(not rows[i].get("agent_patch_size") for i in ids)
    errs = sum(bool(rows[i].get("error")) for i in ids)
    print(f"{name:<16} solved {solved:>3}/{len(ids)}  median {statistics.median(dur) / 60:5.1f} min  "
          f"p90 {sorted(dur)[int(0.9 * (len(dur) - 1))] / 60:5.1f} min  mean calls {statistics.mean(calls):4.1f}  "
          f"empty patches {empty}  errors {errs}")


def main() -> None:
    a_dir, b_dir = Path(sys.argv[1]), Path(sys.argv[2])
    a, b = load(a_dir), load(b_dir)
    ids = sorted(set(a) & set(b))
    print(f"{len(ids)} tasks in both arms ({len(a)} / {len(b)} in each)")
    describe(a_dir.name, a, ids)
    describe(b_dir.name, b, ids)
    only_a = [i for i in ids if a[i].get("resolved") and not b[i].get("resolved")]
    only_b = [i for i in ids if b[i].get("resolved") and not a[i].get("resolved")]
    print(f"discordant: only {a_dir.name} {len(only_a)}, only {b_dir.name} {len(only_b)}, "
          f"exact McNemar p = {mcnemar_exact(len(only_a), len(only_b)):.3f}")
    for name, lst in ((a_dir.name, only_a), (b_dir.name, only_b)):
        if lst:
            print(f"  only {name}: {', '.join(lst)}")


if __name__ == "__main__":
    main()
