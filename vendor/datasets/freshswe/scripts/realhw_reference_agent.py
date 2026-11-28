"""The organizers' reference agent on the real target hardware: Kaggle 4x L4, the competition wheelhouse (vLLM 0.19.1,
swegemma), gemma-4-31b-it-qat-w4a16-ct served as the starter notebook serves it, tasks run one at a time.

The only change to the competition's sample_submission is its eval_config.yaml, set to the budget used in the
decode-speed study (4.5 minutes, 40 tool calls, 80 turns, 180 s per command), so the timeout rate on real hardware can
be compared with the emulated runs on the same 22 official tasks. Every model call is logged (tokens, latency).
Outputs in /kaggle/working: results/ (swegemma task results), calls.jsonl, summary.json.
"""
import asyncio
import glob
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time


def find(pattern):
    hits = sorted(glob.glob(pattern, recursive=True))
    return pathlib.Path(hits[0]) if hits else None


WHEELHOUSE = find("/kaggle/input/**/gemma-4-developer-agent-wheelhouse") or pathlib.Path(
    "/kaggle/input/datasets/metric/gemma-4-developer-agent-wheelhouse")
DATA_DIR = (find("/kaggle/input/**/gemma-4-developer-agent/tasks.jsonl") or
            pathlib.Path("/kaggle/input/competitions/gemma-4-developer-agent/tasks.jsonl")).parent
cfg = find("/kaggle/input/**/gemma-4-31b-it-qat-w4a16-ct/**/config.json")
MODEL_PATH = cfg.parent if cfg else pathlib.Path("/kaggle/input/models/google/gemma-4/other/gemma-4-31b-it-qat-w4a16-ct/2")
WORK = pathlib.Path("/kaggle/working")
TASK_IDS = ["fastapi_13537", "fastapi_13786", "fastapi_13920", "fastapi_14099", "fastapi_14246", "fastapi_14262",
            "fastapi_14266", "fastapi_14360", "fastapi_14458", "fastapi_14479", "fastapi_14791", "fastapi_14964",
            "fastapi_15030", "fastapi_15589", "fastapi_15661", "fastapi_15800", "requests_7427", "rich_3043",
            "rich_3061", "rich_3105", "rich_3480", "rich_3882"]
EVAL = {"timeout_seconds": 180, "max_tool_calls": 40, "max_time_minutes": 4.5, "max_turns": 80}


def install_wheelhouse():
    for k, v in {"LITELLM_LOCAL_MODEL_COST_MAP": "True", "TRANSFORMERS_NO_TF": "1", "TRANSFORMERS_NO_FLAX": "1",
                 "TRANSFORMERS_OFFLINE": "1", "VLLM_WORKER_MULTIPROC_METHOD": "spawn",
                 "VLLM_MEMORY_PROFILER_ESTIMATE_CUDAGRAPHS": "1", "VLLM_ENGINE_READY_TIMEOUT_S": "1200",
                 "VLLM_NO_USAGE_STATS": "1", "OTEL_SDK_DISABLED": "true", "OTEL_PYTHON_DISABLED": "true",
                 "LITELLM_TELEMETRY": "False", "LITELLM_LOG": "WARNING", "OPENAI_API_KEY": "EMPTY",
                 "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"}.items():
        os.environ[k] = v
    for pth in glob.glob("/usr/local/lib/python*/*-packages/*cutlass*.pth"):
        try:
            os.unlink(pth)
        except OSError:
            pass
    tmp = pathlib.Path("/tmp/wheelhouse")
    tmp.mkdir(parents=True, exist_ok=True)
    for w in WHEELHOUSE.rglob("*.whl"):
        if "cutlass" in w.name.lower():
            continue
        name = w.name.replace("cu128", "+cu128") if ("cu128" in w.name and "+" not in w.name) else w.name
        if not (tmp / name).exists():
            os.symlink(w, tmp / name)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--force-reinstall",
                    *sorted(map(str, tmp.glob("*.whl")))], check=True)


def log_calls(path):
    import litellm
    import google.adk.models.lite_llm as adk_lite
    orig = litellm.acompletion

    async def acompletion(*a, **kw):
        t0 = time.monotonic()
        resp = await orig(*a, **kw)
        dt = time.monotonic() - t0
        try:
            u = resp.usage
            rec = {"t": round(time.time(), 2), "prompt_tokens": int(u.prompt_tokens or 0),
                   "completion_tokens": int(u.completion_tokens or 0), "latency_s": round(dt, 3)}
        except Exception:
            rec = {"t": round(time.time(), 2), "latency_s": round(dt, 3)}
        with open(path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        return resp
    litellm.acompletion = acompletion
    if getattr(adk_lite, "acompletion", None) is orig:
        adk_lite.acompletion = acompletion


def main():
    t0 = time.time()
    install_wheelhouse()
    import litellm
    import torch
    import yaml
    from adk_submission import VllmConfig, VllmServer, discover_adapters
    from google.adk.agents.context_cache_config import ContextCacheConfig
    from google.adk.apps._configs import EventsCompactionConfig
    from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS, EvalConfig, build_submission_limits
    from swegemma.evaluate import Evaluator

    litellm.drop_params = True
    sub = WORK / "sample_submission"
    shutil.rmtree(sub, ignore_errors=True)
    shutil.copytree(DATA_DIR / "sample_submission", sub)
    (sub / "eval_config.yaml").write_text(yaml.safe_dump({"evaluation": EVAL}, sort_keys=False))
    adapters = discover_adapters(str(sub), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    amap = getattr(adapters, "adapters", None) or {}
    ranks = []
    for name in amap:
        try:
            ranks.append(int(json.load(open(sub / "adapters" / name / "adapter_config.json")).get("r", 128)))
        except Exception:
            pass
    server = VllmServer(VllmConfig(
        model=str(MODEL_PATH), port=8000, host="127.0.0.1", tool_call_parser="gemma4", reasoning_parser="gemma4",
        max_model_len=32768, dtype="bfloat16", gpu_memory_utilization=0.90, enable_auto_tool_choice=True,
        enable_lora=bool(amap), max_loras=max(1, len(amap)), max_lora_rank=max(ranks) if ranks else 128,
        scheduler_reserve_full_isl=False, tensor_parallel_size=4 if torch.cuda.device_count() >= 4 else 1,
        startup_timeout=60 * 20), adapter_manifest=adapters)
    server.start()
    summary = {"setup_s": round(time.time() - t0), "adapters": sorted(amap), "tasks": len(TASK_IDS), "eval": EVAL}
    try:
        models = server.create_model_registry(aliases=["gemma-4-31b-it-qat-w4a16-ct"], model_prefix="openai/",
                                              api_key="EMPTY")
        log_calls(WORK / "calls.jsonl")
        limits, gen = build_submission_limits()
        cfg = EvalConfig(
            tasks_path=DATA_DIR / "tasks.jsonl", snapshots_dir=DATA_DIR / "snapshots", results_dir=WORK / "results",
            submission_dir=sub, models=models, sandbox="subprocess", task_ids=TASK_IDS,
            timeout_seconds=EVAL["timeout_seconds"], verification_timeout_seconds=300,
            max_time_minutes=EVAL["max_time_minutes"], max_tool_calls=EVAL["max_tool_calls"],
            max_turns=EVAL["max_turns"], limits=limits, generation_constraints=gen, adapter_manifest=adapters,
            context_cache_config=ContextCacheConfig(min_tokens=2048, ttl_seconds=1800, cache_intervals=10),
            events_compaction_config=EventsCompactionConfig(compaction_interval=15, overlap_size=2,
                                                            token_threshold=14336, event_retention_size=5),
            graph_dir=DATA_DIR / "graphs", embeddings_dir=DATA_DIR / "embeddings", wheels_dir=DATA_DIR / "wheels",
            concurrency=1, display_mode="quiet")
        res = asyncio.run(Evaluator(cfg).run())
        rows = []
        for t in res.task_results:
            rows.append({"instance_id": t.instance_id, "resolved": bool(t.resolved), "error": t.error,
                         "tool_calls": getattr(t, "tool_calls", None), "llm_calls": getattr(t, "total_llm_calls", None),
                         "duration_seconds": getattr(t, "duration_seconds", None),
                         "patch_bytes": len(getattr(t, "agent_patch", "") or "")})
        summary.update({"resolved": sum(r["resolved"] for r in rows),
                        "timeouts": sum(1 for r in rows if r["error"] and "timeout" in r["error"]), "rows": rows})
    finally:
        summary["total_s"] = round(time.time() - t0)
        (WORK / "summary.json").write_text(json.dumps(summary, indent=1))
        print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, indent=1), flush=True)
        server.stop()


if __name__ == "__main__":
    main()
