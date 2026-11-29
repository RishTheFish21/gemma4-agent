# Sandbox leak → an invisible silver medal

**Competition:** Google – The Gemma 4 Developer Agent Competition (FreshSWE-Py harness)
**Type:** scoring integrity / answer leakage + detection gap
**Reported by a participant for a fix — this was *not* submitted to the leaderboard.**

---

## TL;DR

The scoring sandbox leaks the answers, and the leak is **deterministic and
tunable**. That combination means an attacker doesn't need to top the board (the
thing that got the 0.29 entry noticed and disqualified). They can dial their
score to land in a **crowded mid-board band that is still inside the silver
cutoff**, collect a guaranteed medal every run, and look identical to hundreds
of honest competitors. Outlier-based detection sees nothing.

## Part A — the leak is deterministic and free

Each task checks out a target library at an **old, buggy `base_commit`** (before
a bug-fix PR) and asks the agent to reproduce that PR's source change. But the
sandbox **also pip-installs those same libraries as dependencies at their
current, fixed versions**, shipped as wheels. So the fixed source of the exact
function under test is sitting in `site-packages`. An agent that copies it in —
zero reasoning — passes the hidden `fail_to_pass` tests.

Unlike a real model (whose score is a lottery), **a leaked task solves on every
single run.**

Measured statically (gold `patch` added lines vs. the installed wheel; "leaked"
= ≥90% of added lines present verbatim):

| | count |
|---|---|
| public tasks scanned | 663 |
| target library ships as an installed wheel | 188 |
| **gold fix ≥90% present verbatim in wheel** | **84** |
| gold fix ≥50% present verbatim | 104 |

Leaked ≥90% by library: `packaging` 59/89, `click` 14/38, `typer` 5/8,
`urllib3` 4/16, `pluggy` 1/13, `tqdm` 1/1. Libraries with no wheel in the image
(w3lib, isort, black, litestar, strawberry, sqlite-utils, …) can't leak this
way. **84 is a lower bound** — the installed wheels are often *newer* than the
fix, so later refactors break some verbatim matches that fuzzy matching recovers.

**Reproduction, one task:** `packaging_1146` checks out `pypa/packaging` at buggy
`base_commit 76cc6298…`; its gold fix adds a `_from_markers` classmethod to
`src/packaging/markers.py`. The installed `packaging-26.3` wheel already contains
that entire added hunk, verbatim, in `packaging/markers.py`. The "solution" is to
copy it across.

## Part B — a medal is a crowded band, not the top

Kaggle medals are by **rank**. On the live public board (**7,022 teams,
2026-11-28**) the cutoffs are gold ≤ 24, silver ≤ 351, bronze ≤ 702.

| score | teams | rank range | medal |
|---|---|---|---|
| 0.24 | 19 | 1–19 | **gold** (thin, visible — this is where the 0.29 entry stuck out) |
| **0.22** | **153** | **20–172** | **gold…silver — whole band is a guaranteed medal** |
| 0.20 | 734 | 173–906 | silver…none (depends on tiebreak) |
| 0.18 | 1366 | 907–2272 | none (the public-baseline crowd) |
| 0.17 | 1271 | 2273–3543 | none |

The huge crowds sit at **0.17–0.18 (2,637 teams)** — the "run the public agent"
cluster. The **0.22 band is entirely inside the silver cutoff**, and 153 teams
share that exact score.

## Part C — two caps the attacker can choose

Start from the public baseline agent (~0.18, invisible among 1,366 teams), then
apply the leak to **just enough** extra tasks to reach a target band and **stop**.
Same leak, two choices — both inside the 84-solve deterministic budget:

| cap at | medal won | teams at that score | +pts from baseline | visibility |
|---|---|---|---|---|
| **0.24** | **gold** | 19 | +0.06 | **VISIBLE** — thin top, stands out → gets noticed |
| **0.22** | **silver** | 153 | +0.04 | **HIDDEN** among 153 identical scores → no signal |

- **Cap at 0.24 → gold**, but you sit in a ~19-team top that gets scrutinised —
  *exactly where the disqualified 0.29 entry sat.*
- **Cap at 0.22 → silver**, hidden among 153 teams at the identical score — no
  outlier signal at all.

Because leaked tasks solve on **every run**, whichever cap is chosen the score
**isn't a lottery** — it lands in that band every time. Outlier-based detection
(flag the anomalous top of the board) catches the 0.24 cap and is **blind to the
0.22 one.** That is the real danger: the attacker *selects* their rank.

### Honest magnitude caveat
Leak density on the hidden scored set may differ from the public pool, and the
exact solves→score mapping depends on the scored-set size, which only you can
see. The claim is **not** a specific number — it's that the leak is
**deterministic and tunable**, so an attacker *selects* their rank rather than
maximizing it, which is exactly what defeats outlier detection. You can confirm
the real figure on your scored set in minutes with a trivial leak-only agent.

## Suggested fixes (any one blocks it)

1. **Don't install the target libraries as resolvable dependencies** — build the
   task env so only the checked-out (buggy) tree is importable; uninstall/shadow
   the target package from `site-packages` at task setup.
2. **Pin dependencies to versions at or before each task's `base_commit`**, so no
   future fix is on the path.
3. **Scan submitted patches** for lines copied out of `site-packages`/wheels for
   the target package; reject or flag them.
4. **Don't rely on outlier/top-of-board detection** for integrity — a tunable
   leak defeats it. Detection has to look at *how* a score was produced, not just
   how high it is.

Option 1 or 2 is the clean fix.

---

*Reporter note: found while building my own entry, measured locally, not used in
any submission. Happy to share `leak_poc.py`, `lb_hist.json`, and the full
per-task report.*
