"""Scores the served-format first-edit probe (kaggle/gate_runner.py edit_probe, kind T).

    .venv/bin/python -I tools/lora/score_edit_probe.py runs/pod/<run>/recall/edit_outputs.json [--probe data/lora/edit_probe.json]
    .venv/bin/python -I tools/lora/score_edit_probe.py --selfcheck      # the reference turns scored against themselves

Per reply: did the model edit at all (rather than read or run something), the same file as a reference edit, and how
many of the reference's new lines it wrote (new = in new_string and not in old_string; lines stripped, blanks dropped):
first = against the row's first reference edit, all = against every reference edit of the row; precision = share of
the reply's new lines that are reference lines. The base is asked twice (name#2): that pair is the probe's own noise.
"""
import argparse, collections, json, re, statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARG = re.compile(r'(\w+):<\|"\|>(.*?)<\|"\|>', re.S)
CALLRE = re.compile(r"<\|tool_call>call:(\w+)\{(.*?)\}<tool_call\|>", re.S)


def edits(text):
    out = []
    for name, body in CALLRE.findall(text):
        if name == "edit_file":
            a = dict(ARG.findall(body))
            out.append((a.get("filepath", ""), a.get("old_string", ""), a.get("new_string", "")))
    return out


def first_call(text):
    m = re.search(r"<\|tool_call>call:(\w+)", text)
    return m.group(1) if m else None


def new_lines(old, new):
    o = {l.strip() for l in old.splitlines() if l.strip()}
    return {l.strip() for l in new.splitlines() if l.strip()} - o


def score(reply, ref):
    ref_e = [e for t in ref for e in edits(t)]
    r_first = new_lines(ref_e[0][1], ref_e[0][2]) if ref_e else set()
    r_all = set().union(*[new_lines(o, n) for _, o, n in ref_e]) if ref_e else set()
    g = edits(reply)
    g_new = set().union(*[new_lines(o, n) for _, o, n in g]) if g else set()
    return {"call": first_call(reply), "edit": bool(g), "same_file": bool(g) and g[0][0].lstrip("./") in {f.lstrip("./") for f, _, _ in ref_e},
            "first": len(g_new & r_first) / len(r_first) if r_first else None,
            "all": len(g_new & r_all) / len(r_all) if r_all else None,
            "precision": len(g_new & r_all) / len(g_new) if g_new else (None if not g else 0.0),
            "ref_lines": len(r_all), "gen_lines": len(g_new)}


def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else float("nan")


ap = argparse.ArgumentParser()
ap.add_argument("outputs", nargs="?")
ap.add_argument("--probe", default="data/lora/edit_probe.json")
ap.add_argument("--selfcheck", action="store_true")
a = ap.parse_args()
probe = {r["id"]: r for r in json.loads((ROOT / a.probe).read_text())}
if a.selfcheck:
    sc = [score(r["ref"][0], r["ref"]) for r in probe.values()]
    print(f"self-check on {len(sc)} rows: edit {mean([s['edit'] for s in sc]):.3f} same_file {mean([s['same_file'] for s in sc]):.3f} "
          f"first {mean([s['first'] for s in sc]):.3f} all {mean([s['all'] for s in sc]):.3f} precision {mean([s['precision'] for s in sc]):.3f}; "
          f"rows whose reference has no new line: {sum(1 for s in sc if s['first'] is None)}; median reference new lines {statistics.median(s['ref_lines'] for s in sc)}")
    raise SystemExit
by = collections.defaultdict(dict)
for r in json.loads(Path(a.outputs).read_text()):
    if r["instance_id"] in probe:
        by[r["kind"].split("@", 1)[1]][r["instance_id"]] = dict(score(r["content"], probe[r["instance_id"]]["ref"]), finish=r.get("finish"), err="error" in r)
names = sorted(by, key=lambda n: (("#" in n), n))
base = next((n for n in names if n + "#2" in by), names[0])
print(f"{'model':40s} {'n':>4s} {'edit':>6s} {'file':>6s} {'first':>6s} {'all':>6s} {'prec':>6s} {'cut':>4s}  vs {base}: higher/lower on 'all'")
for n in [base] + [x for x in names if x != base]:
    d = by[n]; ids = [i for i in d if i in by[base]]
    up = sum(1 for i in ids if (d[i]["all"] or 0) > (by[base][i]["all"] or 0) + 1e-9); dn = sum(1 for i in ids if (d[i]["all"] or 0) < (by[base][i]["all"] or 0) - 1e-9)
    print(f"{n[-40:]:40s} {len(d):4d} {mean([s['edit'] for s in d.values()]):6.3f} {mean([s['same_file'] for s in d.values()]):6.3f} "
          f"{mean([s['first'] for s in d.values()]):6.3f} {mean([s['all'] for s in d.values()]):6.3f} {mean([s['precision'] for s in d.values()]):6.3f} "
          f"{sum(1 for s in d.values() if s['finish'] == 'length'):4d}  {up}/{dn}")
calls = collections.Counter(s["call"] for s in by[base].values())
print("base first call:", dict(calls.most_common(6)))
