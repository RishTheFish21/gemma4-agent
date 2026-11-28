# OOD-45: a post-release, leakage-audited bug-fix split for the Gemma 4 agent harness

45 bugs fixed in 17 open-source Python projects, merged upstream between 2026-09-18 and 2026-10-03, packaged in
the `swegemma` task format of the Gemma 4 Developer Agent competition. Each task ships a rewritten user-style
issue, the original text it was mined from, the gold patch, the test patch, and the failing and passing test
lists. Every task resolves with the gold patch and fails without it, 3 times out of 3, on two platforms.

## Why it exists

The competition's 129 public tasks come from 4 repositories (fastapi, rich, requests, httpx), and the hidden
test set comes from repositories the agent has not seen. OOD-45 is a local proxy for that setting. It also
fixes a problem of tasks mined from pull requests: 43 of the 45 original texts carried part of the fix
(the buggy line, a private helper name, the test name, the file to change). On the released statements the
included checker finds no undeclared residue. That zero holds by construction (the rewriting stopped there), and
29 terms in 13 tasks are kept on purpose and declared in each statement header. A BM25 check that does not use
the checker shows both texts point at the file to edit equally well: the rewrite removes fix material, not the
location (`validation/bm25_per_task.csv`).

## Contents

| Path | What it is |
|---|---|
| `tasks.jsonl` | 45 rows. `swegemma` fields (`instance_id`, `repo`, `base_commit`, `problem_statement`, `patch`, `test_patch`, `FAIL_TO_PASS`, `PASS_TO_PASS`, `created_at`) plus the fields below |
| `statements/<id>.md` | The rewritten statement, with a header: `note` (what changed) and `allow` (names or strings the tests require, with the reason) |
| `snapshots/<id>.tgz` | The repository at `base_commit`, as the harness extracts it |
| `wheels/` | Offline per-repo environment: each wheel stored once in `house/`, and `<set>/manifest.json` maps repo to wheel names. `x86_64-cp313` matches the Docker sandbox image, `x86_64-cp312` matches the Kaggle notebook interpreter |
| `repro/<id>.py` | Runs the snippet of the statement and prints `SYMPTOM:` and `EXPECTED:`; base shows the symptom, gold shows the expected result |
| `validation/` | Per-task results of the Docker gate on amd64 (emulated) and native x86_64, the executed reproductions, and the leakage checks (original, rewritten, and the 129 public tasks as shipped) |
| `tools/` | `ood45_harness.py` (runs the tasks in a Kaggle notebook, see below), leakage checker, BM25 localization check, revalidation and reproduction runners, and the pre-registered analysis |
| `prereg.md` | Hypotheses, cuts and tests of the leakage experiment, frozen before any model run |
| `SHA256SUMS` | Checksums of every file |

### Extra fields in `tasks.jsonl`

| Field | Meaning |
|---|---|
| `problem_statement_original` | The issue or PR body the task was mined from, unchanged |
| `problem_statement_source` | `issue <repo>#<n>` (17 tasks) or `pr_body` (28 tasks) |
| `rewrite_note`, `rewrite_allowed_terms`, `rewrite_allowed_reason` | What the rewrite changed, and the interface terms kept on purpose |
| `env_overlay` | Environment adjustments the task needs beyond the harness contract (empty for 31 tasks) |
| `interface_hint` | The statement names an interface the tests require (5 tasks) |
| `spec_added` | The rewrite states a behaviour the tests check that the original text does not state (7 tasks; 3 are also `interface_hint`). In these 9 tasks the original lacks part of the specification |
| `private_api_f2p` | A failing test calls a private helper, so a fix in another layer can pass the symptom and still fail (7 tasks) |
| `test_coupled` | The tests constrain the implementation beyond the statement (1 task, `kedro_5791`) |
| `merged_at`, `merge_commit`, `pr_url`, `license` | Provenance |

## How the tasks were built

1. **Source.** All 64 pull requests by one contributor that were merged into third-party repositories. 57 change
   Python source and have tests; 52 fail on the base commit and pass with the fix, 3 times out of 3.
2. **Docker gate.** The harness sandbox image (Python 3.13, network off, 4 GB, 2 vCPU), 3 repetitions of base and
   gold, checked with the harness `verify_task`. 45 pass with no flaky test. 7 are excluded for structural
   reasons: a compiled extension (4), network access (1), OS locales (1), and a module shadowing problem caused by
   the harness path setup (1).
3. **Second platform.** The same gate on native x86_64 gives the same 45, with identical test lists and verdicts.
4. **Rewrite.** Every statement was rewritten as a user report: title, observed symptom, reproduction through
   the public API, expected against actual. Out: the file or function to change, the buggy lines, the diff,
   the idea of the fix, test names, identifiers the patch creates. The checker finds 136 residues in 43
   originals and no undeclared residue in the rewrites, plus 29 declared terms in 13 tasks (9 private names
   and 4 module paths among them) that a test imports, an exact message, or text the user sees.
5. **Executed reproductions.** Each statement's snippet runs in the sandbox: 45 of 45 show the symptom on base
   and the expected behaviour with the gold patch. This step corrected 3 statements.

## Use it

```bash
# leakage check, rewritten and original
python tools/check_statement_leakage.py --tasks tasks.jsonl --statements statements --snapshots snapshots
python tools/check_statement_leakage.py --original --tasks tasks.jsonl --snapshots snapshots
```

Run an agent in a Kaggle notebook (4x L4, the competition wheelhouse and model attached):

```python
import sys; sys.path.insert(0, '/kaggle/input/ood45-bugfix-split/tools')
import ood45_harness as ood
run = ood.setup('/kaggle/input/ood45-bugfix-split')   # refuses any swegemma other than 0.2.7 / 0.2.11
task = run.tasks['kedro_5790']['g1']                  # 'g1' rewritten statement, 'g2' original text
# EvalConfig(..., snapshots_dir=run.snapshots, wheels_dir=run.wheels_for(task.repo), sandbox='subprocess')
```

`setup` materializes the wheel directories, accepts wheels for the notebook's Python, keys the harness cache by
wheel set, and installs each task's dependencies in the subprocess sandbox, which the harness does not do on
its own (without it the gold patch fails). It also gives the sandbox what the harness Docker image preinstalls and
the Kaggle notebook image lacks (pytest-timeout 2.1.0, hatchling, editables, pdm-backend, from `wheels/house`),
hides the image's `tox` entry-point plugin from the sandbox (tox's own tests reject it), logs each install to
`results/ood_env_install.jsonl`, and raises when the task's package cannot be imported in the sandbox. The notebook "Evaluate your agent on OOD-45" does all of this with
one setting, the path of your submission. Skip `urllib3_5279` on Python 3.12. Report results with and without
the 14 `env_overlay` tasks, with and without the 9 `interface_hint` or `spec_added` tasks, and as a macro
average per repo, because great-tables holds 12 of the 45 tasks.

## Limitations

- **One contributor wrote all 45 fixes**, so bug classes are similar and the tasks are small (median 6 changed
  source lines, 3 tasks touch more than one source file).
- **Statements are curated, not organic issues.** They were rewritten and checked, but they are not the words of
  an independent user, and in 9 tasks they state more than the original. The originals are kept for comparison.
- **The subprocess sandbox does not confine shell commands** to the workspace, so an agent can read the dataset
  (gold patch included). Audit tool calls, as `tools/analyze_g1g2.py` does, before trusting a score.
- **The leakage checker is lexical.** It catches copied code, names and paths, not a paraphrased fix idea.
- **Post-release, not contamination-free.** Every fix was merged after the Gemma 4 release (2026-03-31) and its
  stated pre-training cutoff (January 2025). Two issue texts are older than that cutoff (has2k1/plotnine#528 from
  2021, posit-dev/great-tables#256 from 2024); their fixes are not.
- **14 tasks need `env_overlay`** (pytest plugins the harness does not inject, packages outside the default
  import path, two optional dependencies removed). polars runs on a pre-built runtime, not one compiled at
  `base_commit`.
- On Python 3.12 (`x86_64-cp312`), `urllib3_5279` does not run: its test server needs `quart-trio==0.13.0`, which
  imports `asyncio.QueueShutDown` (Python 3.13). The other 44 pass the gate on 3.12 (gold resolves, empty patch
  does not).

## Licenses

Each snapshot, patch and test patch keeps the license of its project: MIT (24 tasks), Apache-2.0 (11),
BSD-3-Clause (9), BSD-2-Clause (1); the per-task value is in `tasks.jsonl`. Wheels keep their own licenses.
The curated material (rewritten statements, annotations, validation results) is released under CC-BY-4.0,
and the code in `tools/` and `repro/` under MIT.

## Citation

Rodrigo Palma. *OOD-45: An Instrument for Measuring Statement Leakage and Harness Error in Gemma 4 Coding
Agents*. Writeup in the Gemma 4 Developer Agent Paper Track, Kaggle, 2026.
https://www.kaggle.com/competitions/gemma-4-developer-agent-paper/writeups
