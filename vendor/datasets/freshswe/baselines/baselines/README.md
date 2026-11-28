# Baselines

One file per run: `{run}.jsonl` holds one line per scorable task (`instance_id`, `repo`, `resolved`, `test_exit_code`,
`tool_calls`, `total_llm_calls`, `duration_seconds`, `agent_patch_size`, `error`); `patches/{run}/{instance_id}.diff` is
the agent's final patch as the harness scored it; `{run}.excluded.txt` lists results left out because the task's
environment did not finish installing (the test output reports a missing module that the task's lock pins). Those
tasks were re-run; a result is only ever scored from a complete environment.

## Setup (all runs)

- **Model:** Gemma 4 31B-it through OpenRouter (provider CoreWeave). The competition serves
  `gemma-4-31b-it-qat-w4a16-ct` with vLLM on 4x L4, which no hosted API offers, so absolute rates are not
  leaderboard rates.
- **Harness:** google-adk 1.36.1 and swegemma 0.2.11, the competition's, with its subprocess sandbox made scorer-like:
  a clean CPython 3.13 venv per task holding only the scorer image's base tools plus the task's lock (installed
  offline by `sandbox/setup.py`), a private network namespace, a 4 GiB address-space cap, and the test runners masked
  as in the scorer's container. Verification is the harness's own.
- **Budget (every configuration):** 40 tool calls, 80 turns, 180 s per command, 10 minutes per task. Tool calls and
  turns bind; the time cap is loose so that API latency does not decide outcomes.

## Runs

| Run | Configuration | Tasks |
|---|---|---|
| `v50n_fresh_full_s1`, `v50n_fresh_full_s2` | tuned agent (v5.0n): our prompt, temperature 0.7, thinking off | FreshSWE-Py full |
| `v50n_issue_as_pr_s1` | tuned agent | the 167 issue-stated tasks with the pull-request description as the statement instead (`eval_tasks_issue_as_pr.jsonl`) |
| `sample_fresh_lite_s1` + `sample_fresh_rest_s1` | reference agent: the organizers' public sample submission, unchanged (thinking on, 4,096-token budget, code-analysis sub-agent) | FreshSWE-Py full (lite split + the remaining 385 tasks) |
| `qwen3coder_fresh_lite_s1` | Qwen3-Coder-30B-A3B with the tuned agent's prompt | FreshSWE-Py lite |
| `*_official_s1`, `*_official_s2` | tuned (`v50n_*`) and reference (`sample_*`) agents, plus ablations of the reference agent: `sample_nothink_*` (thinking off), `sample_deadline_*` (deadline rule added to its prompt) | the competition's public tasks rebuilt and validated with the same pipeline (109 of 129); per-task results only, since the tasks and any patches to them are competition data |

Run names with `lb_tpsNN` were run under a 4.5-minute limit per task with every model call padded to NN tokens per
second (`run_eval.py --emulate-tps NN`); runs without it use the 10-minute budget below and no padding.
`realhw/` holds the reference agent run unchanged on the scorer's hardware (Kaggle 4x L4, the competition's vLLM
build, 4.5-minute limit) on 22 official tasks drawn as `random.Random(7).sample(sorted(ids), 22)` from the 109:
`budget4096/` with its default thinking budget, `budget512/` with the thinking budget set to 512 and `nothink/` with thinking off (the same edit as `sample_nothink`; script `validation/scripts/realhw_nothink_kaggle.py`); `summary.json` has
per-task outcomes and an `outcomes` count (resolved, timeout, context-window failure, read from each row's error
string), and `calls.jsonl` one line per model call (tokens, latency). The sample submission's two LoRA adapters
(`main_lora`, `tool_lora`) are untrained: every `lora_B` matrix is zero, so serving the base model, as the hosted runs
do, gives the same agent.

An empty `{run}.excluded.txt` means no result was excluded.

The tuned agent's prompt is not redistributed; the reference agent is the competition's public sample submission.

The runs were executed with `validation/scripts/run_eval.py` (one container per shard, `modal_eval.py`); results were
read back and checked with `modal_collect.py` and `env_fail.py`, and summarized with `baseline_stats.py`.
