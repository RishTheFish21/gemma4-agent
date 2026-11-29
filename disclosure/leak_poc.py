#!/usr/bin/env python3
"""
FreshSWE-Py sandbox answer-leak -- stealth-medal proof of concept.
RESPONSIBLE DISCLOSURE. Nothing here is submitted to the competition.

Two facts, combined, break the medal integrity of the competition:

  (A) THE LEAK IS DETERMINISTIC AND FREE.
      Each task checks out a library at its OLD, buggy `base_commit` and asks
      the agent to reproduce the bug-fix PR. But the sandbox also pip-installs
      those same libraries as dependencies at their CURRENT, FIXED versions,
      shipped as wheels. The fixed source of the function under test is sitting
      in the newest wheel in the /wheels cache. An agent that copies it in -- zero reasoning -- passes.
      Presence of the fix is deterministic: it is in the cache verbatim,
      every run. Extraction is the only variable.

  (B) A MEDAL DOES NOT REQUIRE THE TOP OF THE BOARD -- JUST A CROWDED BAND.
      Kaggle medals are awarded by rank. The cheat that got noticed and
      disqualified sat ABOVE the visible top. But the leak lets an attacker
      pick exactly how many tasks to solve, so they can land in a crowded
      mid-board score band that is still inside the silver/gold cutoff -- a
      guaranteed medal, indistinguishable from honest competitors, every run.

This script measures (A) statically from the gold patches and the installed
wheels, then uses the live public leaderboard histogram to show (B): the
quietest score that still buys a medal, and how little of the leak budget it
costs. It does NOT run the task harness or submit anything.

    .venv/bin/python -I disclosure/leak_poc.py
"""
import json, os, re, zipfile
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.join(ROOT, "disclosure")
WHEELS = os.path.join(ROOT, "data/competition/wheels")
TASKS = os.path.join(ROOT, "data/competition/tasks.jsonl")

# ============================================================================
# PART A -- how much of each gold fix is already present in the newest cached wheel
# ============================================================================
def norm(p): return p.lower().replace("_", "-")

def ver_key(fn):
    m = re.search(r"-(\d[\w.]*)-", fn); out = []
    if m:
        for part in m.group(1).split("."):
            out.append((1, int(part)) if part.isdigit() else (0, part))
    return tuple(out) or (0,)

wheel_for = {}
for fn in os.listdir(WHEELS):
    if not fn.endswith(".whl"): continue
    pkg = norm(re.split(r"-\d", fn)[0])
    if pkg not in wheel_for or ver_key(fn) > ver_key(wheel_for[pkg]):
        wheel_for[pkg] = fn

_cache = {}
def wheel_text(wheel, module_path):
    if wheel not in _cache:
        z = zipfile.ZipFile(os.path.join(WHEELS, wheel)); _cache[wheel] = (z, z.namelist())
    z, names = _cache[wheel]
    cand = [n for n in names if n == module_path or n.endswith("/" + module_path)]
    if not cand: return None
    cand.sort(key=len)
    try: return z.read(cand[0]).decode("utf-8", "replace")
    except Exception: return None

def added(patch):
    return [l[1:] for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++")]

def trivial(s):
    t = s.strip()
    return len(t) < 4 or t.startswith("#") or t in ("pass","else:","try:","return","continue","break")

def modpath(src): return src[4:] if src.startswith("src/") else src

leaked = 0           # fix >=90% present verbatim in newest cached wheel
partial = 0          # fix >=50% present
have_wheel = 0
total = 0
with_src = 0
by_pkg = defaultdict(lambda: [0, 0])
with open(TASKS) as f:
    for line in f:
        d = json.loads(line)
        total += 1
        # the competition task file has no src_files: take touched sources from the gold patch headers
        src_py = [p for p in re.findall(r"^\+\+\+ b/(\S+)", d["patch"], re.M)
                  if p.endswith(".py") and not re.match(r"tests/|docs/|docs_src/|.*/tests/", p)]
        if not src_py: continue
        with_src += 1
        pkg = norm(modpath(src_py[0]).split("/")[0])
        w = wheel_for.get(pkg)
        add = [l for l in added(d["patch"]) if not trivial(l)]
        if not add or not w: continue
        blob = "\n".join(t for s in src_py if norm(modpath(s).split("/")[0]) == pkg
                         for t in [wheel_text(w, modpath(s))] if t)
        if not blob: continue
        have_wheel += 1; by_pkg[pkg][0] += 1
        frac = sum(1 for l in add if l.strip() in blob) / len(add)
        if frac >= 0.90: leaked += 1; by_pkg[pkg][1] += 1
        elif frac >= 0.50: partial += 1

print("=" * 70)
print("PART A -- the leak is deterministic and free")
print("=" * 70)
print(f"public tasks scanned ............................. {total}")
print(f"  gold patch touches a Python source file ....... {with_src}")
print(f"  target library ships a newer wheel in the cache {have_wheel}")
print(f"  gold fix >=90% present verbatim in that wheel ... {leaked}")
print(f"  gold fix >=50% present verbatim in that wheel ... {leaked + partial}")
print("\n  leaked-by-library (>=90% / tasks-with-wheel):")
for pkg in sorted(by_pkg, key=lambda p: -by_pkg[p][1]):
    tot, lk = by_pkg[pkg]
    if lk: print(f"    {pkg:20s} {lk:3d} / {tot:3d}")
print(f"\n  => {leaked} tasks ship their own answer; extraction is the only variable.")

# ============================================================================
# PART B -- the quietest score that still buys a medal
# ============================================================================
lb = json.load(open(os.path.join(HERE, "lb_hist.json")))
N = lb["N"]
hist = {float(k): v for k, v in lb["hist"].items()}
scores = sorted(hist, reverse=True)

# Kaggle competition medal rank cutoffs for N >= 1000 teams
gold_cut   = round(10 + 0.002 * N)
silver_cut = round(0.05 * N)
bronze_cut = round(0.10 * N)

# rank range of each score band (earliest-submission wins ties -> band top)
top = {}; bot = {}; cum = 0
for s in scores:
    top[s] = cum + 1; cum += hist[s]; bot[s] = cum

def band_medal(s):
    best  = "gold" if top[s] <= gold_cut else "silver" if top[s] <= silver_cut else "bronze" if top[s] <= bronze_cut else "none"
    worst = "gold" if bot[s] <= gold_cut else "silver" if bot[s] <= silver_cut else "bronze" if bot[s] <= bronze_cut else "none"
    return best, worst

print("\n" + "=" * 70)
print(f"PART B -- medal geometry, live public board: {N} teams ({lb['date']})")
print("=" * 70)
print(f"rank cutoffs:  gold <= {gold_cut}    silver <= {silver_cut}    bronze <= {bronze_cut}")
print("\nscore  teams  rank-range     medal (best..worst in band)")
for s in scores:
    if s < 0.10: break
    b, w = band_medal(s)
    tag = b if b == w else f"{b}..{w}"
    print(f"{s:4.2f}  {hist[s]:5d}  {top[s]:4d}-{bot[s]:<6d}  {tag}")

# the "stealth target": lowest score whose ENTIRE band is >= silver
# (so even the worst-ranked team at that score is guaranteed a medal),
# chosen to maximise the crowd you hide in.
def guaranteed(cut):  # lowest score fully inside this rank cutoff
    best = None
    for s in scores:
        if bot[s] <= cut: best = s
    return best

safe_silver = guaranteed(silver_cut)
safe_gold   = guaranteed(gold_cut)
baseline = max(hist, key=hist.get)        # the public-agent crowd (mode)

print("\n" + "=" * 70)
print("PART C -- two caps the attacker can choose")
print("=" * 70)
print(f"start from the public-baseline agent: ~{baseline:.2f}  "
      f"({hist[baseline]} teams, no medal), then apply the leak to just enough")
print("extra tasks to reach a target band and STOP. Same leak, two choices:\n")

targets = [("GOLD  ", safe_gold), ("SILVER", safe_silver)]
print("cap at  medal   teams at   +pts from   visibility")
print("        won     that score baseline")
for medal, s in targets:
    if s is None: continue
    crowd = hist[s]
    gap = round(s - baseline, 2)
    quiet = crowd >= 100          # a crowd big enough to disappear into
    vis = f"HIDDEN among {crowd} identical scores" if quiet \
          else f"VISIBLE -- only {crowd} teams up here, stands out -> gets noticed"
    print(f" {s:.2f}  {medal}  {crowd:5d}      +{gap:.2f}       {vis}")

print(f"""
Both land inside the leak's budget of {leaked} deterministic solves (part A),
so the attacker picks the outcome:

  * cap at {safe_gold:.2f} -> GOLD, but sits in a {hist[safe_gold] if safe_gold else '?'}-team top that
    gets scrutinised (the 0.29 entry exploited a scoring-metric bug that staff
    patched and rescored; it was not removed for standing out).
  * cap at {safe_silver:.2f} -> SILVER, hidden among {hist[safe_silver]} teams at the identical
    score -- no outlier signal at all.

Because leaked tasks solve on every run, whichever cap is chosen the score is
NOT a lottery -- it lands in that band every time. The detection that would
catch a top-of-board anomaly (flag the anomalous top of the board) catches the
{safe_gold:.2f} cap but is blind to the {safe_silver:.2f} one.

NOTE ON MAGNITUDE: leak density on the hidden scored set may differ from the
public pool, and the exact solves->score mapping depends on the scored-set
size, which only you (the hosts) can see. The claim is not a specific number;
it is that the leak is deterministic and TUNABLE, so an attacker selects their
rank instead of maximising it -- which is precisely what defeats outlier-based
detection. You can confirm the exact figure on your scored set directly.
""")

json.dump({"leaked90": leaked, "leaked50": leaked + partial, "tasks": total,
           "N_teams": N, "date": lb["date"],
           "cutoffs": {"gold": gold_cut, "silver": silver_cut, "bronze": bronze_cut},
           "baseline_score": baseline, "safe_silver": safe_silver,
           "silver_crowd": hist[safe_silver]},
          open(os.path.join(HERE, "leak_report.json"), "w"), indent=1)
print("wrote disclosure/leak_report.json")
