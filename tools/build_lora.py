"""Build a submission bundle that carries a LoRA adapter.

    .venv/bin/python -I tools/build_lora.py <name> <base bundle> <adapter dir|none> [--alpha A] [--system lora|keep]
        [--thinking N] [--calls N] [--max-output N] [--teacher]

<adapter dir> holds adapter_config.json and adapter_model.safetensors as exported by tools/lora/train_lora.py
(fetch it from the pod first); `none` builds the same settings without an adapter (the control arm).
--system lora swaps in the one-line system prompt the converted teacher trajectories were rendered with.
--teacher is the serving side of tools/lora/build_whole.py's rows: one-line system prompt, thinking off
(thinking_budget 0 -> enable_thinking false, so the prompt of every step is a prefix of the trained history),
the three code-graph tools removed (the rows are rendered with six tools and no code-graph section: the teacher never
calls them and their declarations cost about 600 prompt tokens of the 14,336 the scorer allows before it compacts),
40 tool calls (the budget written into the training prompts; 8 minutes and 80 turns come from the base bundle)
and a 2048-token output cap (teacher trajectories end near 27k tokens of a 32k window; a smaller reserve for the
reply leaves more room before the server refuses the request).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_env  # noqa: E402

GRAPH_TOOLS = ("get_code_neighbors", "search_similar_code", "get_code_subgraph")
p = argparse.ArgumentParser()
p.add_argument("name"); p.add_argument("base"); p.add_argument("adapter")
p.add_argument("--alpha", type=float)
p.add_argument("--system", choices=["lora", "keep"], default="keep")
p.add_argument("--thinking", type=int); p.add_argument("--calls", type=int); p.add_argument("--max-output", type=int)
p.add_argument("--teacher", action="store_true")
p.add_argument("--teacher-think", type=int, metavar="BUDGET", help="serving side of build_whole.py --thoughts rows: as "
               "--teacher, but thinking on with this budget (thoughts stay in the history, as in the rows)")
a = p.parse_args()
if a.teacher:
    a.system, a.thinking, a.calls, a.max_output = "lora", 0, a.calls or 40, a.max_output or 2048
if a.teacher_think:
    a.system, a.thinking, a.calls, a.max_output = "lora", a.teacher_think, a.calls or 40, a.max_output or 4096
ad = None if a.adapter == "none" else Path(a.adapter)
build_env.build_lora(a.name, a.base, ad, alpha=a.alpha, system=build_env.LORA_SYSTEM if a.system == "lora" else None,
                     thinking=a.thinking, calls=a.calls, max_output=a.max_output,
                     drop_tools=GRAPH_TOOLS if (a.teacher or a.teacher_think) else ())
extra = f"adapter {ad.name}" if ad else "no adapter"
print(f"wrote submissions/{a.name}: {a.base} + {extra}" + (" (teacher settings: one-line prompt, thinking off, six tools, 40 calls)" if a.teacher else ""))
