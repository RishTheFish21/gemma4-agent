# Sandbox leak → an invisible silver medal

**Competition:** Google – The Gemma 4 Developer Agent Competition (`swegemma` harness)
**Type:** scoring integrity / answer leakage + detection gap
**Reported by a participant for a fix — this was *not* submitted to the leaderboard.**

---

## TL;DR

The scoring sandbox leaks the answers, and the leak is **deterministic and
tunable**. That combination means an attacker doesn't need to top the board.
They can dial their score to land in a **crowded mid-board band that is still
inside the silver cutoff** and look identical to hundreds of honest competitors.
Outlier-based detection sees nothing.

The earlier 0.29 entry is a different mechanism: it exploited a bug in the
scoring metric, which staff patched and rescored. It was not removed for
standing out at the top, and it says nothing about whether this leak would be
seen.

## Part A — the leak is deterministic and free

Each task checks out a target library at an **old, buggy `base_commit`** (before
a bug-fix PR) and asks the agent to reproduce that PR's source change. But the
sandbox **also ships a wheel cache at `/wheels` that holds later, fixed releases
of those same libraries**. So the fixed source of the exact function under test
is on disk in the newest wheel in the cache. An agent that unzips it and copies
the change in can pass the hidden `fail_to_pass` tests without reasoning about
the bug.

Unlike a model's score, presence of the fix is deterministic — the added lines
are in the cache verbatim. Extraction is not: on the 39-task screen, 7 resolved
and 22 hits shipped a patch that failed. Fix the extractor and the cap becomes a
dial rather than a bet.

Measured statically on the competition's public task file
(`data/competition/tasks.jsonl`, 129 tasks; gold `patch` added lines vs. the
newest wheel in the cache; "leaked" = ≥90% of added lines present verbatim):

| | count |
|---|---|
| public tasks | 129 |
| gold patch changes a Python source file | 126 |
| that file is in the newest cached wheel of the target library | 122 |
| **gold fix ≥90% present verbatim in wheel** | **77** |
| gold fix ≥50% present verbatim | 106 |

Leaked ≥90% by library: `rich` 42/48, `fastapi` 29/62, `requests` 6/12; these
denominators sum to the 122. The three tasks with no Python source file are
`fastapi` tasks whose gold patch only touches `docs_src/`. The one `httpx` task
is not among the 122: its first source file is `src/ahttpx/_parsers.py`, there
is no `ahttpx` wheel in the cache, and the `httpx` files it edits
(`src/httpx/_pool.py` and others) are not in the cached `httpx-0.28.1` wheel. **77 is a lower bound**
— the cached wheels are often *newer* than the fix, so later refactors break
some verbatim matches that fuzzy matching recovers.

Whether the hidden scorer's private wheel set contains these wheels is
unmeasured; the whole claim assumes it does.

The same scan on FreshSWE-Py, a third-party dataset that imitates this harness,
gives the wider 33-repository view (663 tasks, 84 at ≥90%, most of them
`packaging`). Those are not competition tasks and are not counted above.

**Reproduction, one task:** `rich_3052` checks out `Textualize/rich` at buggy
`base_commit 7a168a27…`; its gold fix adds a `case_sensitive` option to
`PromptBase` in `rich/prompt.py`. The cached `rich-15.0.0` wheel already contains
every one of the 23 non-trivial added lines, verbatim, in `rich/prompt.py`. The
"solution" is to copy them across.

## Part B — a medal is a crowded band, not the top

Kaggle medals are by **rank**, and they are decided on the private board, which
is a fresh draw; the public board below only shows where the bands sit. On the
live public board (**7,022 teams,
2026-11-28**) the cutoffs are gold ≤ 24, silver ≤ 351, bronze ≤ 702.

| score | teams | rank range | medal |
|---|---|---|---|
| 0.24 | 19 | 1–19 | **gold** (thin, visible) |
| **0.22** | **153** | **20–172** | **gold…silver — whole band is inside the medal cutoff** |
| 0.20 | 734 | 173–906 | silver…none (depends on tiebreak) |
| 0.18 | 1366 | 907–2272 | none (the public-baseline crowd) |
| 0.17 | 1271 | 2273–3543 | none |

The huge crowds sit at **0.17–0.18 (2,637 teams)** — the "run the public agent"
cluster. The **0.22 band is entirely inside the silver cutoff**, and 153 teams
share that exact score.

## Part C — two caps the attacker can choose

Start from the public baseline agent (~0.18, invisible among 1,366 teams), then
apply the leak to **just enough** extra tasks to reach a target band and **stop**.
Same leak, two choices — both far inside the 77 tasks where the fix is present:

| cap at | medal won | teams at that score | +pts from baseline | visibility |
|---|---|---|---|---|
| **0.24** | **gold** | 19 | +0.06 | **VISIBLE** — thin top, stands out → gets noticed |
| **0.22** | **silver at worst** | 153 | +0.04 | **HIDDEN** among 153 identical scores → no signal |

0.22 is the silver boundary, not its interior. Determinism removes variance on
the attacker's side; it does not move a quantile of a noisy population. With no
margin, 0.22 is a coin flip on the line, and 0.24 is the version with margin —
which is the thin visible top again.

- **Cap at 0.24 → gold**, but you sit in a ~19-team top that gets scrutinised.
- **Cap at 0.22 → silver at worst**, hidden among 153 teams at the identical
  score — no outlier signal at all.

Because presence of the fix is deterministic, the leaked share of the score
**isn't a lottery** once extraction works. Outlier-based detection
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

1. **Remove or pin the wheel cache.** The agent reads `/wheels`, so removing the
   target package from `site-packages` alone changes nothing. Either prune the
   cache to releases at or before each task's `base_commit`, or drop the cache
   from the image.
2. **Keep the environment at the checkout's own version** for the same reason —
   pin dependencies to releases at or before `base_commit` so no later fix is on
   the path.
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
