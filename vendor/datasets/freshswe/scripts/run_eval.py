"""Run the official swegemma 0.2.11 harness on CPU with Gemma 4 31B served through OpenRouter.

Differences from the scorer, all intentional and documented:
- sandbox: subprocess backend, made scorer-like: per-sandbox CPython 3.13 venv with only the image's base tools
  (no host site-packages), pytest masked in the agent sandbox as in Container A, every command run with no
  network (fresh namespace, loopback up) and a 4 GiB address-space cap;
- dependencies: the dataset's sandbox/setup.py installs each task's pinned lock offline;
- model: google/gemma-4-31b-it on OpenRouter pinned to one provider (fp4 weights), not vLLM W4A16 on 4xL4.

Usage: run_eval.py --tasks T.jsonl --snapshots DIR --graphs DIR --embeddings DIR --submission DIR --results DIR
                   [--provider CoreWeave] [--concurrency 3] [--task-ids ...]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import shlex
import subprocess
import sys
from pathlib import Path

LO_UP = ("/usr/bin/python3 -c 'import socket,fcntl,struct;s=socket.socket();"
         "f=struct.unpack(\"16sH\",fcntl.ioctl(s,0x8913,struct.pack(\"16sH\",b\"lo\",0)+bytes(22))[:18])[1];"
         "fcntl.ioctl(s,0x8914,struct.pack(\"16sH\",b\"lo\",f|0x41)+bytes(22))' 2>/dev/null; ")
MEM_KB = 4 * 1024 * 1024
SETUP_TIMEOUT = 1800   # sandbox/setup.py (per-task offline env install), not an agent command
UV = os.environ.get("UV_BIN", "/root/.local/bin/uv")
PY313 = os.environ.get("PY313", "/usr/bin/python3.13")
WHEELHOUSE = Path("/opt/freshswe/wheelhouse")


def _netns_cmd() -> list[str]:
    """`unshare -n` as real root (Linux VM); `unshare -rn` inside gVisor (Modal), where loopback is already up.
    FRESHSWE_ALLOW_NETWORK=1 runs without isolation where no namespace can be created (e.g. a Kaggle notebook);
    the scorer has no network, so results from such a run can only be optimistic for tasks that would use it."""
    for cmd in (["unshare", "-n", "--"], ["unshare", "-rn", "--"]):
        if subprocess.run(cmd + ["true"], capture_output=True).returncode == 0:
            return cmd
    if os.environ.get("FRESHSWE_ALLOW_NETWORK") == "1":
        print("warning: no network namespace available; commands run with network access", file=sys.stderr)
        return []
    raise RuntimeError("no network namespace available (set FRESHSWE_ALLOW_NETWORK=1 to run without isolation)")
BASE_PKGS = ["pip", "pytest", "pytest-timeout==2.1.0", "typer", "pdm-backend", "setuptools", "wheel", "poetry-core",
             "hatchling", "flit-core", "editables", "hatch-vcs", "hatch-fancy-pypi-readme", "setuptools-scm",
             "uv-build"]


def patch_harness():
    import adk_eval_core.sandbox as aes
    import swegemma.harness.container_setup as cs
    import swegemma.sandbox.subprocess as ss

    orig_exec = ss.execute_subprocess_command
    netns = _netns_cmd()

    def isolated_exec(command, cwd, env, timeout=300, **kw):
        if isinstance(command, list) and command[:2] == ["/bin/bash", "-c"]:
            inner = f"ulimit -v {MEM_KB}; " + command[2]
            command = netns + ["/bin/bash", "-c", LO_UP + inner]
        return orig_exec(command, cwd, env, timeout, **kw)

    ss.execute_subprocess_command = isolated_exec

    class ScorerLikeSubprocessManager(ss.SubprocessManager):
        """Subprocess sandbox with a clean CPython 3.13 venv holding only the scorer image's base tools."""

        def __init__(self, timeout_seconds: int = 300):
            super().__init__(timeout_seconds=timeout_seconds, system_site_packages=False)

        def exec(self, sandbox_id, command, *, timeout=None):
            # The scorer's tasks come with prebuilt environments; ours are installed by sandbox/setup.py inside the
            # task's sandbox. Large locks (litestar, strawberry: ~230 pins) can exceed the 300 s command timeout on a
            # loaded container, which left half-installed envs. Setup gets its own budget; agent commands keep 300 s.
            if isinstance(command, str) and command.startswith(("python3 /tmp/setup.py", "python3 /sandbox/setup.py")):
                timeout = max(timeout or 0, SETUP_TIMEOUT)
            return super().exec(sandbox_id, command, timeout=timeout)

        def start(self) -> str:
            sid = super().start()
            venv_dir = self._sandboxes[sid]["venv"]
            subprocess.run(["rm", "-rf", str(venv_dir)], check=True)
            subprocess.run([UV, "venv", "-q", "--python", PY313, "--seed", str(venv_dir)],
                           check=True, capture_output=True)
            r = subprocess.run([UV, "pip", "install", "-q", "--python", str(venv_dir / "bin" / "python"),
                                "--offline", "--no-index", "--find-links", str(WHEELHOUSE)] + BASE_PKGS,
                               capture_output=True, text=True)
            if r.returncode:
                raise RuntimeError("base tools install failed: " + r.stderr[-500:])
            return sid

    # Container A masks pytest; the stock subprocess backend skips that to protect the host.
    # Our sandboxes have their own venvs, so apply it as the scorer does.
    orig_disable = cs.disable_test_runners_in_sandbox

    def disable_like_scorer(docker, container_id):
        real = ss.SubprocessManager

        class _NotSubprocess:  # makes the isinstance guard in the original function false
            pass
        ss.SubprocessManager = _NotSubprocess
        try:
            return orig_disable(docker, container_id)
        finally:
            ss.SubprocessManager = real

    cs.disable_test_runners_in_sandbox = disable_like_scorer
    for mod_name in list(sys.modules):
        mod = sys.modules[mod_name]
        if mod_name.startswith("swegemma") and getattr(mod, "disable_test_runners_in_sandbox", None) is orig_disable:
            mod.disable_test_runners_in_sandbox = disable_like_scorer
    return ScorerLikeSubprocessManager


def patch_litellm_thinking():
    """The harness expresses thinking as vLLM chat_template_kwargs; OpenRouter takes a `reasoning` object."""
    import litellm

    orig = litellm.acompletion

    async def acompletion(*a, **kw):
        eb = dict(kw.get("extra_body") or {})
        ctk = dict(eb.pop("chat_template_kwargs", None) or {})
        budget = eb.pop("thinking_token_budget", None)
        if "enable_thinking" in ctk:
            r = {"enabled": bool(ctk["enable_thinking"])}
            if r["enabled"] and budget:
                r["max_tokens"] = int(budget)
            eb["reasoning"] = r
        kw.pop("reasoning_effort", None)
        kw["extra_body"] = eb
        return await orig(*a, **kw)

    litellm.acompletion = acompletion
    import google.adk.models.lite_llm as adk_lite
    if getattr(adk_lite, "acompletion", None) is orig:
        adk_lite.acompletion = acompletion


def patch_emulated_speed(decode_tps: float, call_log: Path | None = None):
    """Emulate the scorer's generation speed: after each hosted call returns, wait until the call has taken as long as
    generating its output tokens (thinking included) at `decode_tps` would. The harness's own wall-clock budget
    (max_time_minutes) then binds the way it does on the scorer's 4x L4, instead of a fast API making time free.
    With `call_log`, every call appends one JSON line: prompt/completion tokens, hosted latency, padding added, and
    the effective seconds, so the realized speed of each run can be audited (a call slower than the target is not
    padded, and its extra latency is reported as `over_s`)."""
    import json as _json
    import time
    import litellm
    import google.adk.models.lite_llm as adk_lite

    orig = litellm.acompletion

    async def acompletion(*a, **kw):
        t0 = time.monotonic()
        resp = await orig(*a, **kw)
        api_s = time.monotonic() - t0
        try:
            out = int(getattr(resp.usage, "completion_tokens", 0) or 0)
            inp = int(getattr(resp.usage, "prompt_tokens", 0) or 0)
        except Exception:
            out, inp = 0, 0
        target = out / decode_tps
        wait = target - api_s
        if wait > 0:
            await asyncio.sleep(wait)
        if call_log is not None:
            try:
                with open(call_log, "a") as f:
                    f.write(_json.dumps({"t": round(time.time(), 2), "prompt_tokens": inp, "completion_tokens": out,
                                         "api_s": round(api_s, 3), "pad_s": round(max(wait, 0.0), 3),
                                         "over_s": round(max(-wait, 0.0), 3),
                                         "task": asyncio.current_task().get_name() if asyncio.current_task() else ""})
                            + "\n")
            except Exception:
                pass
        return resp

    litellm.acompletion = acompletion
    if getattr(adk_lite, "acompletion", None) is orig:
        adk_lite.acompletion = acompletion


def build_models(provider: str, model: str = "google/gemma-4-31b-it"):
    from adk_submission import ModelRegistry
    from google.adk.models.lite_llm import LiteLlm

    key = os.environ.get("OPENROUTER_API_KEY") or Path("/root/.secrets/openrouter").read_text().strip()
    extra = {"provider": {"order": [provider], "allow_fallbacks": False, "require_parameters": True}}
    models = ModelRegistry()
    # adapter names route to the base model: LoRA adapters cannot be served by a hosted endpoint
    for alias in ("gemma-4-31b-it-qat-w4a16-ct", "gemma-4-31b-it", "main_lora", "tool_lora"):
        models.register(alias, LiteLlm(model=f"openai/{model}", api_base="https://openrouter.ai/api/v1",
                                       api_key=key, num_retries=5, extra_body=extra))
    return models


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", required=True, type=Path)
    ap.add_argument("--snapshots", required=True, type=Path)
    ap.add_argument("--graphs", required=True)
    ap.add_argument("--embeddings", required=True)
    ap.add_argument("--submission", required=True, type=Path)
    ap.add_argument("--results", required=True, type=Path)
    ap.add_argument("--provider", default="CoreWeave")
    ap.add_argument("--model", default="google/gemma-4-31b-it", help="OpenRouter model id (every alias routes to it)")
    ap.add_argument("--emulate-tps", type=float, default=0.0,
                    help="pad each model call to the time it would take at this decode speed (tokens/s); 0 = off")
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--task-ids", nargs="*")
    ap.add_argument("--max-time-minutes", type=float)
    ap.add_argument("--max-tool-calls", type=int)
    ap.add_argument("--max-turns", type=int)
    ap.add_argument("--timeout-seconds", type=int)
    ap.add_argument("--ids-file", type=Path, help="evaluate only these instance_ids (one per line or splits json key)")
    ap.add_argument("--chunk", type=int, default=0, help="evaluate at most N not-yet-done tasks into a new part_k dir")
    args = ap.parse_args()

    import json
    all_ids = [json.loads(l)["instance_id"] for l in open(args.tasks)]
    if args.ids_file:
        txt = args.ids_file.read_text()
        wanted = set(json.loads(txt)["lite"]) if args.ids_file.suffix == ".json" else set(txt.split())
        all_ids = [i for i in all_ids if i in wanted]
    if args.task_ids:
        all_ids = [i for i in all_ids if i in set(args.task_ids)]
    args.results.mkdir(parents=True, exist_ok=True)
    done = set()
    parts = sorted(args.results.glob("part_*"))
    for part in parts:
        f = part / "task_results.jsonl"
        if f.exists():
            done |= {json.loads(l)["instance_id"] for l in open(f) if l.strip()}
    todo = [i for i in all_ids if i not in done]
    if args.chunk:
        todo = todo[: args.chunk]
    if not todo:
        print(f"nothing to do ({len(done)} done)")
        return
    out_dir = args.results / f"part_{len(parts):03d}"
    print(f"{len(done)} done, running {len(todo)} into {out_dir}", flush=True)

    from google.adk.apps.app import EventsCompactionConfig
    from swegemma.evaluate import EvalConfig, Evaluator
    import yaml

    Manager = patch_harness()
    if "gemma" in args.model:      # the reasoning switch only applies to Gemma 4; other models get no reasoning field
        patch_litellm_thinking()
    else:
        import litellm
        orig = litellm.acompletion

        async def acompletion(*a, **kw):
            eb = dict(kw.get("extra_body") or {})
            eb.pop("chat_template_kwargs", None)
            eb.pop("thinking_token_budget", None)
            kw.pop("reasoning_effort", None)
            kw["extra_body"] = eb
            return await orig(*a, **kw)
        litellm.acompletion = acompletion
        import google.adk.models.lite_llm as adk_lite
        if getattr(adk_lite, "acompletion", None) is orig:
            adk_lite.acompletion = acompletion
    ev = (yaml.safe_load(open(args.submission / "eval_config.yaml")) or {}).get("evaluation", {}) \
        if (args.submission / "eval_config.yaml").exists() else {}
    if args.emulate_tps:
        out_dir.mkdir(parents=True, exist_ok=True)
        patch_emulated_speed(args.emulate_tps, out_dir / "calls.jsonl")
    config = EvalConfig(
        tasks_path=args.tasks, snapshots_dir=args.snapshots, results_dir=out_dir,
        submission_dir=args.submission, models=build_models(args.provider, args.model), sandbox="subprocess",
        graph_dir=args.graphs, embeddings_dir=args.embeddings,
        timeout_seconds=args.timeout_seconds or ev.get("timeout_seconds"),
        max_time_minutes=args.max_time_minutes or ev.get("max_time_minutes"),
        max_tool_calls=args.max_tool_calls or ev.get("max_tool_calls"),
        max_turns=args.max_turns or ev.get("max_turns"),
        verification_timeout_seconds=300,
        task_ids=todo, concurrency=args.concurrency, display_mode="quiet",
        events_compaction_config=EventsCompactionConfig(compaction_interval=15, overlap_size=2,
                                                        token_threshold=14336, event_retention_size=5),
    )
    evaluator = Evaluator(config)
    evaluator.sandbox = evaluator.docker = Manager(timeout_seconds=config.harness.command_timeout_seconds or 300)
    result = asyncio.run(evaluator.run())
    print(f"resolved {result.resolved}/{result.total} ({result.resolution_rate:.2%})")


if __name__ == "__main__":
    main()
