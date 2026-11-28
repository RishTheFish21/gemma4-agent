# FreshSWE-Py

Post-release software-engineering tasks for small offline coding agents, in the exact data layout of the
Kaggle *Google – The Gemma 4 Developer Agent* competition.

- **663 tasks from 33 public Python repositories**, every one created after Gemma 4's public release (2026-04-02).
- **Validated under the competition scorer's own conventions** (swegemma 0.2.x verification): pytest.ini
  overwrite, root conftest header, `-p no:anyio`, file-level targets taken from `test_patch`, `PYTHONSAFEPATH`,
  no network, 4 GiB address-space cap, 300 s timeout, CPython 3.13, and a JUnit report small enough for the
  harness to read back (10 MiB). Each task fails before the fix, passes with it, and passes again on a rerun.
- **Pinned per-task environments**: the project's own `uv.lock` when it has one, otherwise its declared
  dependencies resolved as of the base commit's date (`uv --exclude-newer`).
- **Drop-in**: `swegemma eval --tasks tasks.jsonl --snapshots-dir snapshots --image freshswe-sandbox:latest`.

## Layout

| Path | Contents |
| --- | --- |
| `tasks.jsonl` | Competition schema (`instance_id, repo, base_commit, problem_statement, hints_text, patch, test_patch, created_at`) plus metadata fields the official loader ignores |
| `splits.json` | `full`; `lite` (at most 12 tasks per repository, spread over time; 278); `issue` (the 167 tasks whose statement is the issue the fix closes, the closest match to a user's bug report) |
| `snapshots/<instance_id>.tgz` | Git repository at `base_commit`, one commit (`base <sha>`), no forward history |
| `graphs/<repo>_<base_commit>.json` | Code graph in the competition's node-link schema (swe-graphbench builder) |
| `embeddings/<repo>_<base_commit>.npz` | One float32[256] vector per graph node (TF-IDF over identifier sub-tokens + truncated SVD) |
| `locks/<base_commit>.txt` | The exact environment each task was validated in |
| `sandbox/setup.py` | Drop-in sandbox setup: installs the task's lock offline, then the competition's fast path |
| `docker/Dockerfile` | `freshswe-sandbox` image: `python:3.13-slim` as in `Dockerfile.public`, plus the offline wheelhouse |
| `baselines/` | Per-task results and agent patches for every baseline run (tuned agent, the organizers' reference agent, Qwen3-Coder, speed-emulated runs on the rebuilt public tasks, and two runs on the scorer's own 4x L4 hardware); see `baselines/README.md` |
| `paper/` | The paper (PDF) and its figures |
| `validation/` | Per-task validation records; `scorer_audit.json` (why 277 of 1,143 real fixes cannot pass the scorer even with the reference patch); `target_check.json` (our pytest targets equal the harness's on all 1,143 candidates); `public_tasks.jsonl` (the 129 public tasks as rebuilt here: outcome, patch size and JUnit counts, no task content); `env_today_pydantic_settings.jsonl`; `stats.json`, `extras.json`, `localization.json`, `power_empirical.json`, `regime_stats.json`, `scorer_speed.json` (analyses quoted in the paper); `memprobe_choice.json(l)` and `memprobe_likelihood.json(l)` (the two memorization probes in the paper's Limitations, one row per probe, no code text); `scripts/` |

## Reproducing the paper's numbers

The analysis scripts in `validation/scripts/` were written against the project tree. `make_layout.py` rebuilds that tree
from this dataset with links (no copies), after which each script runs unchanged:

```bash
python3 validation/scripts/make_layout.py . /tmp/fsp && cd /tmp/fsp
python3 pipeline/audit.py            # data/scorer_audit.json, identical to validation/scorer_audit.json
python3 pipeline/regime_stats.py     # runs/export/regime_stats.json (Table 4, Figure 1c)
python3 pipeline/power_empirical.py runs/export v50n_fresh_full_s1 v50n_fresh_full_s2   # Figure 1b
python3 pipeline/date_models.py release/validation/memprobe_likelihood.jsonl /tmp/out    # memorization models
```

Notes: `power_empirical.json` quotes power from its `power` list; `band` repeats the simulation across the 95% interval
of the disagreement rate, so the same setting differs by about one point of Monte Carlo error. `regime_stats.json`'s
`no_library_edit` counts need the agents' patches on the public tasks, which are competition data and not released;
the paper does not use them. An empty `baselines/*.excluded.txt` means no result was excluded.

## Fields added to the competition schema

| Field | Meaning |
| --- | --- |
| `fail_to_pass_tests` / `pass_to_pass_tests` | JUnit test ids that fail before and pass after the gold patch / pass in both (deliberately not named `FAIL_TO_PASS`/`PASS_TO_PASS`: swegemma 0.2.11 would turn them into required nodes) |
| `statement_source` | `issue`, `pr`, `commit+changelog` or `commit`: where the problem statement came from |
| `merge_commit`, `pr_number` | Upstream provenance |
| `src_files`, `src_lines_changed`, `f2p_count`, `p2p_count`, `gold_test_seconds`, `env_kind` | Difficulty and environment metadata |

## Licenses

Task content comes from the listed open-source repositories under their own licenses (MIT, BSD, Apache-2.0).
`sandbox/setup.py` follows the competition's Apache-2.0 `sandbox/setup.py`; graphs are built with
swe-graphbench (Apache-2.0). Scripts in `validation/` are released under Apache-2.0.

## AI assistance

The mining, validation and packaging code and this documentation were written with AI assistance (Claude).
No task content was generated by a model: problem statements are the upstream issue the fix closes (167 tasks), the pull request description (411), or the commit message (85, of which 37 include a changelog entry).
