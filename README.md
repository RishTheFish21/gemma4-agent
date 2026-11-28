# gemma4-agent

Workspace for the Kaggle **Gemma 4 Developer Agent** competition. Strategy and evidence: [PLAN.md](PLAN.md).

## Layout
| Path | What |
|---|---|
| `submissions/main31b/` | Main-track bundle: g4-evalkit's `fast4h` (Apache-2.0) minus `get_code_subgraph` (it can hang the parser) |
| `submissions/e4b_base/`, `submissions/e4b_think4k/` | E4B baseline and experiment #1 (thinking budget 1024 vs 4096) |
| `tools/vllm_gemma4_parse.py` | Verbatim copy of the scorer's vLLM 0.19.1 gemma4 tool-call parser |
| `tools/parity_proxy.py` | OpenAI-compatible proxy: llama.cpp generation, then parsing exactly like the scorer |
| `tools/test_parser_bugs.py` | Reproduces the backtick-swallow and array-hang bugs |
| `kaggle/gate_runner.py` | Kaggle notebook template: A/B of bundles on L4x4, or the CPU gold-patch check (built by `tools/kaggle_gate.py`) |
| `kaggle/scorer_sandbox.py` | `DockerSandbox`: a scorer-faithful task sandbox for Kaggle (CPython 3.13, the image's packages, the harness's wheel injection) |
| `kaggle/gold_check.py` | Grades gold and empty patches through the harness's `verify_task`, to validate a sandbox |
| `tools/kaggle_submit.py`, `tools/kaggle_gate.py`, `tools/compare_runs.py` | Submit a bundle, build/push the gate notebook, compare two gate arms task by task |
| `tools/build_scorer_env.py` | Pushes the CPU notebook `rishadsy/g4-scorer-env`, whose output gives the offline gate CPython 3.13 and wheels |
| `scripts/serve_e4b.sh` | Starts llama-server (E4B QAT q4_0, 32K context) plus the proxy on :8001 |
| `vendor/` | Reused code with licenses: `moving-failures` (MIT: repo-tools skill, line-number `edit.py`, unseen100 task list), `harness-audit` (Apache-2.0: BM25 `localize-code` skill), `g4-evalkit` (Apache-2.0: Kaggle gate template, bundles, run notes) |
| `models/`, `data/`, `runs/` | Git-ignored: model weights, competition data, run outputs |

## Already set up
- Homebrew `llama.cpp` 0.9.0 and `uv`
- `.venv` (Python 3.12) with `kaggle`, `huggingface_hub`, `networkx`, `numpy`, and the scorer's harness from the official wheelhouse (`swegemma` 0.2.11, `adk_submission` 0.2.13, `adk_eval_core` 0.1.0, `google_adk` 1.36.1, `google_genai` 2.11.0; wheels in `data/wheelhouse/`)
- `models/gemma-4-E4B-qat/gemma-4-E4B_q4_0-it.gguf` (Google's official QAT build, 5.15 GB)
- `data/g4-mined-kodikas/`: `kodikas/g4-mined-benchmark` (Apache-2.0), 68 mined rich/fastapi tasks outside the public set, with its own grader and a seeded 35/11/22 split. It replaces `goth55/g4-mined`, which is no longer public.

## Validate bundles before submitting
```bash
.venv/bin/python tools/validate_bundle.py submissions/main31b submissions/e4b_base submissions/e4b_think4k
```
This runs the official `adk_submission` structural checks and compiles the agent tree with the scorer's tool names, so a typo or unknown tool fails here. It does not check the numeric ranges of generation settings.

## You need to do these (they use your accounts)
1. **Join the competition and accept the rules** at kaggle.com/competitions/gemma-4-developer-agent.
2. **Create a Kaggle API token**: kaggle.com → Settings → API → "Create New Token". Save the `KGAT_…` token to `~/.kaggle/access_token` with `chmod 600` (the command Kaggle shows does both). The installed `kaggle` 2.2.5 reads that file automatically.
3. Then download the data (about 22 GB for the competition data, including snapshots):
   ```bash
   .venv/bin/kaggle competitions download -c gemma-4-developer-agent -p data/competition
   ```
   (The wheelhouse and the mined tasks are already downloaded. Neither needs the rules.)

## Submit a bundle
The competition only takes notebook submissions. This packs the bundle into a tiny CPU notebook that writes `submission.zip`, pushes it and submits it. Only one submission can be pending at a time.
```bash
.venv/bin/python tools/kaggle_submit.py submissions/main31b -m "description" --yes
```

## A/B bundles on Kaggle (L4x4, the scorer's vLLM settings)
```bash
.venv/bin/python tools/kaggle_gate.py submissions/e4b_base submissions/e4b_think4k --run r002 --yes
```
This runs every bundle on the 68 mined tasks at concurrency 12, each graded by the official harness. Without `--yes` it's a dry run. `--repo fastapi` (or `rich`) limits the run to one repo's tasks.

Kaggle notebooks can't run Docker, so tasks run in `kaggle/scorer_sandbox.py`'s `DockerSandbox`. It's a CPython 3.13 venv holding only the scorer image's packages, and the harness's own Docker code path unpacks the competition's task wheels into it. The stock subprocess sandbox instead exposed the notebook's Python 3.12 packages and their pytest plugins, which crashed every FastAPI test in r001. GPU notebooks in this competition can't enable internet, so the notebook runs fully offline. CPython 3.13, the image's packages and the wheels missing from the public cache come from the output of the CPU notebook `rishadsy/g4-scorer-env`, which the gate attaches as an input. Push it once with `.venv/bin/python tools/build_scorer_env.py --yes` and wait for it to finish. (A private dataset would be simpler, but Kaggle never finished registering one for this account.) Task commands run with pip and uv set to offline.

**After any sandbox change, run the gold check first.** It runs on CPU and uses no GPU quota:
```bash
.venv/bin/python tools/kaggle_gate.py --gold --run g001 --yes
```
It grades every task's gold patch, which must resolve, and an empty patch, which must not. Only tasks that pass both are gradable under the scorer's environment: 44 of the 68 mined tasks (g002) and 47 of the 129 public tasks (g003, `--data competition`). Restrict an A/B to them with `--valid-from runs/kaggle/g002/gold/gold_check.jsonl`. The runner also fills in dependencies missing from the public wheel cache (typing-inspection, h11 and others, from that notebook's `task_extra/`) and clears the harness's stale wheel-bundle cache. It writes `gold/gold_summary.json`, fetched with `.venv/bin/kaggle kernels output rishadsy/g4-gold -p runs/kaggle/g001`. The same check runs locally on rich tasks (FastAPI needs Linux wheels):
```bash
.venv/bin/python kaggle/gold_check.py --tasks data/g4-mined-kodikas/tasks.jsonl --snapshots data/g4-mined-kodikas/snapshots --wheels data/competition/wheels --docker-dir data/competition/docker --sandbox-dir data/competition/sandbox --ids mined_rich_2923 mined_rich_2449
```
When the A/B notebook finishes:
```bash
.venv/bin/kaggle kernels output rishadsy/g4-gate -p runs/kaggle/r002
```
```bash
.venv/bin/python -I tools/compare_runs.py runs/kaggle/r002/results/e4b_base runs/kaggle/r002/results/e4b_think4k
```

## Run E4B locally (Docker sandbox, scorer parsing)
One-time setup (already done on this Mac):
```bash
colima start --cpu 4 --memory 6 --disk 60 --vm-type vz --vz-rosetta
```
```bash
docker build --platform linux/amd64 -f docker/ctx/Dockerfile.public -t swebench-sandbox:latest docker/ctx
```
The sandbox is the competition's own `Dockerfile.public` (Python 3.13, `/wheels` from the competition data). It runs as linux/amd64 under Rosetta because some task wheels (for example `pydantic_core`) are x86-only, as on the scorer.

Then start the model and proxy in one terminal:
```bash
scripts/serve_e4b.sh
```
and run tasks in another:
```bash
scripts/run_local_eval.sh submissions/e4b_base data/g4-mined-kodikas/tasks.jsonl data/g4-mined-kodikas/snapshots mined_rich_2201
```
Results (patches, test logs, traces) go to `runs/local/<bundle>/<timestamp>/`. Raw model output and parsed calls are logged to `runs/proxy.jsonl`.

## Measured on this Mac (M5, 24 GB)
- E4B QAT q4_0 on llama.cpp Metal: about **10–11 tok/s decode** and about 650 tok/s prefill. The scorer runs it at about 65 tok/s.
- Use the Mac for mechanism checks on 10–20 tasks. Run A/B comparisons in the Kaggle gate notebook (`tools/kaggle_gate.py`).
- Smoke test of the proxy: `.venv/bin/python -I tools/smoke_chat.py`. It should print an `edit_file` tool call.
