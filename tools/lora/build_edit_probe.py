"""Held-out "first edit" probe for adapter screening (served format, no agent run).

Each row of data/lora/whole_v3_plan_bf.jsonl is a reference-edit trajectory in the Budget-Fit prompt format, already
tokenized as served. The probe cuts a row just before its first edit_file turn; the model (base or adapter) then
writes that turn, and tools/lora/score_edit_probe.py compares its new lines with the reference edits of the row.
Rows any variant of the TPU sessions tz31f / tz31g could have trained on are left out: the trainer's own selection
(kaggle/tpu_runner.py gather_rows: excluded repos, max_len, validation split by issue hash, shuffle with the seed) is
replayed here and the first HEAD rows of every variant's order are dropped.

    .tvenv/bin/python -I tools/lora/build_edit_probe.py [--n 150] [--head 400]
"""
import argparse, hashlib, json, random
from pathlib import Path
from tokenizers import Tokenizer

ROOT = Path(__file__).resolve().parents[2]
CALL, EDIT = 48, 8982  # <|tool_call>; third token after it for call:edit_file
VARIANTS = [{"max_len": 8192, "val_frac": 0.006, "seed": 42}, {"max_len": 10240, "val_frac": 0.006, "seed": 42}]


def is_val(issue, frac):
    return int(hashlib.sha256(str(issue).encode()).hexdigest(), 16) % 10_000 < frac * 10_000


def is_edit(seg):
    if CALL not in seg:
        return False
    j = seg.index(CALL)
    return len(seg) > j + 3 and seg[j + 3] == EDIT


ap = argparse.ArgumentParser()
ap.add_argument("--rows", default="data/lora/whole_v3_plan_bf.jsonl")
ap.add_argument("--n", type=int, default=150)
ap.add_argument("--head", type=int, default=400, help="rows at the head of each variant's order that may have been trained on")
ap.add_argument("--max-prefix", type=int, default=9000)
ap.add_argument("--out", default="data/lora/edit_probe.json")
a = ap.parse_args()
tok = Tokenizer.from_file(str(ROOT / "data/models/gemma-4-e4b-it-qat-w4a16-ct/tokenizer.json"))
banned = set(json.loads((ROOT / "data/lora/exclude_eval_repos.json").read_text()))
rows, seen = [], set()
for line in open(ROOT / a.rows):
    d = json.loads(line)
    if d["issue"] in seen:
        continue
    seen.add(d["issue"])
    if d.get("repo") in banned:
        continue
    rows.append(d)
used = set()
for v in VARIANTS:
    train = [r for r in rows if len(r["ids"]) <= v["max_len"] and not is_val(r["issue"], v["val_frac"])]
    random.Random(v["seed"]).shuffle(train)
    used |= {r["issue"] for r in train[:a.head]}
free = [r for r in rows if r["issue"] not in used and len(r["ids"]) <= 10240]
random.Random(7).shuffle(free)
out, repos = [], {}
for r in free:
    edits = [(s, e) for s, e in r["spans"] if is_edit(r["ids"][s:e])]
    if not edits or edits[0][0] > a.max_prefix or repos.get(r["repo"], 0) >= 2:
        continue
    repos[r["repo"]] = repos.get(r["repo"], 0) + 1
    out.append({"id": r["issue"], "repo": r["repo"], "prefix": r["ids"][:edits[0][0]],
                "ref": [tok.decode(r["ids"][s:e], skip_special_tokens=False) for s, e in edits]})
    if len(out) >= a.n:
        break
Path(ROOT / a.out).write_text(json.dumps(out))
n = [len(o["prefix"]) for o in out]
print(f"rows {len(rows)}, possibly trained {len(used)}, free {len(free)}; probe {len(out)} rows from {len(repos)} repos, "
      f"prefix tokens median {sorted(n)[len(n) // 2]} max {max(n)}, reference edits per row {sum(len(o['ref']) for o in out) / len(out):.1f}; "
      f"{(ROOT / a.out).stat().st_size / 1e6:.1f} MB -> {a.out}")
print(repr(out[0]["ref"][0][:400]))
