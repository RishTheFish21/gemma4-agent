"""Compare the gradable task sets of two repair checks: tools/gradable_diff.py OLD.jsonl NEW.jsonl"""
import json, sys

def load(p):
    rows = [json.loads(l) for l in open(p) if l.strip()]
    gold = {r["instance_id"] for r in rows if r["kind"] == "gold" and r["resolved"]}
    empty_fail = {r["instance_id"] for r in rows if r["kind"] == "empty" and not r["resolved"]}
    return gold & empty_fail, gold, {r["instance_id"] for r in rows}

a, ag, aall = load(sys.argv[1]); b, bg, ball = load(sys.argv[2])
print(f"old: {len(a)} gradable of {len(aall)} (gold resolves {len(ag)});  new: {len(b)} of {len(ball)} (gold resolves {len(bg)})")
print("gained:", " ".join(sorted(b - a)) or "-")
print("lost:  ", " ".join(sorted(a - b)) or "-")
