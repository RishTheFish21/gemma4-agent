"""Check submission bundles the way the scorer loads them, before spending a Kaggle submission.

    .venv/bin/python tools/validate_bundle.py submissions/main31b submissions/e4b_base ...

For each bundle it runs:
1. the official structural checks (adk_submission.validate_directory with swegemma's competition limits:
   file types, file counts and sizes, no symlinks, one root agent);
2. exactly one declared base model, and that it's one of the four allowed ones;
3. a full compile of the agent tree (adk_submission.compile_submission) with the scorer's tool names
   stubbed and a dummy model endpoint. So YAML typos, unknown tools, and generation-config values
   outside the allowed ranges fail here.
"""
from __future__ import annotations

import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

from adk_submission import ModelRegistry, compile_submission, discover_adapters  # noqa: E402
from adk_submission.discovery import discover_declared_models, validate_directory  # noqa: E402
from google.adk.models.lite_llm import LiteLlm  # noqa: E402
from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS, build_submission_limits  # noqa: E402

ALLOWED_MODELS = {f"gemma-4-{s}-it-qat-w4a16-ct" for s in ("31b", "12b", "e4b", "e2b")}


def _stub(name):
    def f(**kwargs) -> str:
        return "{}"
    f.__name__ = name
    return f


def check(d: Path) -> bool:
    limits, gen = build_submission_limits()
    try:
        validate_directory(d, limits)
        declared = discover_declared_models(d)
        if len(declared) != 1:
            raise ValueError(f"needs exactly one declared model, found {sorted(declared)}")
        model = next(iter(declared))
        if model not in ALLOWED_MODELS:
            raise ValueError(f"model {model!r} is not one of {sorted(ALLOWED_MODELS)}")
        registry = ModelRegistry()
        registry.register(model, LiteLlm(model=f"openai/{model}", api_base="http://127.0.0.1:9/v1", api_key="x"))
        adapters = discover_adapters(str(d), adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
        tools ={name: _stub(name) for name in _tool_names()}
        agent = compile_submission(d, tools, registry, limits=limits, generation_constraints=gen,
                                   adapter_manifest=adapters)
        size = sum(p.stat().st_size for p in d.rglob("*") if p.is_file())
        subs = len(getattr(agent, "sub_agents", []) or [])
        print(f"ok    {d.name:<16} {size / 1e3:9.1f} kB  model={model}  root={agent.name}  sub_agents={subs}")
        return True
    except Exception as e:  # report every bundle, don't stop at the first broken one
        print(f"FAIL  {d.name:<16} {type(e).__name__}: {str(e)[:400]}")
        return False


def _tool_names():
    import swegemma.tools as t
    return [n for n in t.__all__ if not n.startswith("_") and n not in
            ("budget_gated", "create_tools", "error_response", "ok_response")]


if __name__ == "__main__":
    ok = [check(Path(p)) for p in sys.argv[1:]]
    sys.exit(0 if ok and all(ok) else 1)
