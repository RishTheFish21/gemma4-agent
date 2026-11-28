"""The harness's own task-prompt text after the problem statement, with @@TREE@@ where the directory tree goes.

    .venv/bin/python tools/lora/prompt_tail.py data/lora/prompt_tail.json [--calls 40 --minutes 8 --turns 80]

Calls swegemma's build_agent_prompt (the function the scorer's harness uses) so the wording is the harness's, not a
copy. Written for both cases: with the code-graph section (graph and embedding files exist for the task's repository,
as they do for the competition's tasks) and without.
"""
import argparse, json, tempfile
from pathlib import Path
from types import SimpleNamespace as NS
from swegemma.harness.agent_runner import build_agent_prompt, _PRUNED_TOP_DIRS

A = argparse.ArgumentParser(); A.add_argument("out"); A.add_argument("--calls", type=int, default=40)
A.add_argument("--minutes", type=int, default=8); A.add_argument("--turns", type=int, default=80)
a = A.parse_args()
TOOLS = ["run_command", "read_file", "edit_file", "write_file", "get_status", "submit_patch", "get_code_neighbors",
         "search_similar_code", "get_code_subgraph"]
out = {"pruned_top_dirs": list(_PRUNED_TOP_DIRS), "calls": a.calls, "minutes": a.minutes, "turns": a.turns}
with tempfile.TemporaryDirectory() as d:
    (Path(d) / "o_r.json").write_text("x" * 200); (Path(d) / "o_r.npz").write_text("x" * 200)
    for key, gdir in (("with_graph", d), ("no_graph", None)):
        cfg = NS(budget=NS(time_minutes=a.minutes, tool_calls=a.calls, turns=a.turns, cost_usd=None),
                 harness=NS(command_timeout_seconds=240, max_stdout_chars=5000, max_file_lines=150, max_file_chars=10000),
                 graph_dir=gdir, embeddings_dir=gdir, enable_sandbox_testing=True)
        task = NS(repo="o/r", problem_statement="@@PS@@", hints_text="", base_commit=None)
        p = build_agent_prompt(task, cfg, "@@TREE@@", enable_sandbox_testing=True, declared_tools=TOOLS)
        head = "You are evaluating a software engineering task for repository o/r.\n\nProblem Statement:\n@@PS@@\n\n"
        assert p.startswith(head) and p.count("@@TREE@@") == 1, p[:200]
        out[key] = p[len(head):]
        assert out[key].startswith("## Task Budget")
Path(a.out).write_text(json.dumps(out, indent=1))
print(out["with_graph"][:2400])
