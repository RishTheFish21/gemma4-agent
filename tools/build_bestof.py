"""Generate a best-of-N E4B bundle: N independent attempts, then a mechanical pick.

    .venv/bin/python -I tools/build_bestof.py                       # submissions/e4b_best3 from e4b_base
    .venv/bin/python -I tools/build_bestof.py --n 2 --out submissions/e4b_best2

Why: across the r002/r004 mined arms, 8 different tasks were solved (union) against 3-5 per arm, while E4B uses
about 2 of its 5 minutes and stops on its own. On the scorer (one task at a time, about 65 tok/s) one E4B attempt
takes roughly a minute, so N attempts fit inside the same max_time_minutes 5 that main31b already runs with.

Structure (all declarative; see HARNESS_README 2.3):
  agent.yaml            SequentialAgent: attempt_1 .. attempt_N, picker
  sub_agents/attempt_k  LlmAgent, include_contents none (independent), the base prompt with the task text
                        ({problem_description}) inline, no submit_patch. Last call saves `git diff` to
                        /tmp/attempt<k>.patch and resets the checkout.
  sub_agents/picker     LlmAgent with the `pick` skill: runs bundle_src/best_of/pick.py (apply, compile, existing
                        module tests vs the clean checkout, then agreement between attempts), then submit_patch.
The harness ends a session at the first text reply after submit_patch, and only the picker can submit. If the
picker never submits, the harness still captures the working tree, where pick.py has applied the chosen patch.
"""
from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = "gemma-4-e4b-it-qat-w4a16-ct"
TEMPS = [0.2, 0.4, 0.6, 0.6, 0.6]

INTRO = """You are attempt {k} of {n} at fixing an issue in a Python repository checked out at /workspace. Each attempt starts from the same clean checkout and works on its own; afterwards a checker tries every attempt's patch and keeps the best one. So work fast and commit to a concrete fix: a plausible patch from you is worth more than a perfect plan. You write roughly 30 tokens a second: every 300 tokens you produce, in thoughts, file contents or commands, costs about ten seconds.

## The issue

{{problem_description}}

## Plan: about 12 tool calls for this attempt, first edit by call 8

**Hard limit: your 14th call in this attempt is the save command in step 5, whatever state you're in.** The attempts after you share the same budget, and an unsaved attempt is lost. If a tool result says few calls remain, save now.
"""

SAVE = ("git add -N . && git diff > /tmp/attempt{k}.patch; git checkout -q -- .; git reset -q; "
        "wc -l < /tmp/attempt{k}.patch")

STEPS_4_6 = """4. **Check once with the real tests.** Run the existing test file for the module you changed: `python3 -m pytest tests/test_<module>.py -x -q 2>&1 | tail -15`. If you aren't sure of the file name, `ls tests | grep <module>` first; a guessed path wastes the call. One call, a few seconds. Read the result like this:
   - A traceback that passes through a file you edited (a SyntaxError in it, an assertion in a test of the function you changed) means your edit is wrong. Re-read the exact lines you changed and fix them.
   - An error before any test runs (`ImportError while loading conftest`, `no collectors`, `error during collection`, a module the sandbox lacks, a path that doesn't exist) or a failing test whose traceback never touches a file you edited was already there: don't chase it.
   - "All passed" only means you broke nothing, since the grading tests aren't here.
   Don't check with `python -c`, don't write scripts or scratch files, and don't run the whole suite.
5. **Save, always, as your last call.** Run exactly this command, unchanged:

       {save}

   It stores your patch for the checker and resets the checkout for the next attempt. Do it even if you're unsure of your fix, and even if you never edited anything.
6. **Stop.** Then answer with one short sentence and call nothing else. Never `rm` anything, and never run `git` commands other than the save command."""

PICKER = """You are the last step. Earlier attempts each saved a patch; a script now checks them and applies the best one.

1. Call `run_skill_script` with `skill_name` "pick" and `file_path` "scripts/pick.py", and no other arguments.
2. Then call `submit_patch`, whatever the script printed.
3. Then reply with one short sentence and call nothing else.

Don't read files, edit anything or run other commands."""

SKILL_MD = """---
name: pick
description: Checks the patches saved by the earlier attempts (apply, compile, existing module tests) and applies the best one to /workspace.
---
Run `scripts/pick.py` with no arguments. It prints one line per candidate and which one it applied.
"""


def attempt_prompt(base: str, k: int, n: int) -> str:
    body = base.split("\n## Plan", 1)[1].split("\n", 1)[1]  # drop the intro and the plan header
    body = body.replace("3. **Edit by call 12.** Count your calls. If you reach call 12 without",
                        "3. **Edit by call 8.** Count your calls. If you reach call 8 without")
    body = body.replace("When a tool result says 10 calls remain and you still haven't edited, your next call is an edit. ",
                        "")
    start = body.index("4. **Bank it.**")
    end = body.index("\n## Rules")
    body = body[:start] + STEPS_4_6.format(save=SAVE.format(k=k)) + "\n" + body[end:]
    body = body.replace("Then `read_file` those lines to confirm and `submit_patch`.",
                        "Then `read_file` those lines to confirm.")
    body = body.replace("the graders use their own copy of the tests, and `submit_patch` drops changes to those files",
                        "the graders use their own copy of the tests, and the checker drops changes to those files")
    out = INTRO.format(k=k, n=n) + body
    assert "submit_patch" not in out, re.findall(r".{60}submit_patch.{60}", out)
    stray = [m for m in re.findall(r"\{+[^{}]*\}+", out) if m != "{problem_description}"]
    assert not stray, f"ADK would try to template these: {stray}"
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=3)
    ap.add_argument("--base", default="submissions/e4b_base")
    ap.add_argument("--out", default=None)
    ap.add_argument("--max-time", type=float, default=5)
    args = ap.parse_args()
    out = ROOT / (args.out or f"submissions/e4b_best{args.n}")
    base = ROOT / args.base
    if out.exists():
        shutil.rmtree(out)
    (out / "sub_agents").mkdir(parents=True)
    (out / "prompts").mkdir()
    (out / "configs").mkdir()
    (out / "skills" / "pick" / "scripts").mkdir(parents=True)
    base_prompt = (base / "prompts" / "system.md").read_text()
    base_sampling = (base / "configs" / "sampling.yaml").read_text()
    name = out.name
    subs = []
    for k in range(1, args.n + 1):
        (out / "prompts" / f"attempt_{k}.md").write_text(attempt_prompt(base_prompt, k, args.n))
        (out / "configs" / f"sampling_{k}.yaml").write_text(
            re.sub(r"(?m)^temperature: .*$", f"temperature: {TEMPS[k - 1]}", base_sampling))
        (out / "sub_agents" / f"attempt_{k}.yaml").write_text(f"""name: attempt_{k}
model: {MODEL}
description: Independent attempt {k} of {args.n} at the fix; saves its patch to /tmp/attempt{k}.patch.
instruction: !include ../prompts/attempt_{k}.md
include_contents: none
tools:
  - run_command
  - read_file
  - edit_file
  - write_file
  - get_status
  - get_code_neighbors
  - search_similar_code
generate_content_config: !include ../configs/sampling_{k}.yaml
""")
        subs.append(f"  - config_path: sub_agents/attempt_{k}.yaml")
    (out / "prompts" / "picker.md").write_text(PICKER)
    (out / "configs" / "sampling_picker.yaml").write_text(
        "temperature: 0.0\nmax_output_tokens: 2048\nthinking_config:\n  thinking_budget: 256\n  include_thoughts: true\n")
    (out / "sub_agents" / "picker.yaml").write_text(f"""name: picker
model: {MODEL}
description: Checks the saved attempt patches, applies the best one and submits it.
instruction: !include ../prompts/picker.md
include_contents: none
skills:
  - skills/pick
tools:
  - get_status
  - submit_patch
generate_content_config: !include ../configs/sampling_picker.yaml
""")
    subs.append("  - config_path: sub_agents/picker.yaml")
    (out / "skills" / "pick" / "SKILL.md").write_text(SKILL_MD)
    shutil.copy2(ROOT / "bundle_src" / "best_of" / "pick.py", out / "skills" / "pick" / "scripts" / "pick.py")
    (out / "agent.yaml").write_text(f"""agent_class: SequentialAgent
name: swe_{name}
description: {args.n} independent E4B attempts, then a mechanical pick (tools/build_bestof.py)
sub_agents:
""" + "\n".join(subs) + "\n")
    calls = 18 * args.n + 6
    (out / "eval_config.yaml").write_text(f"""# Generated by tools/build_bestof.py. {args.n} attempts of about 12 calls each plus the picker share one budget.
# max_time_minutes stays at main31b's 5: on the scorer one E4B attempt takes about a minute.
evaluation:
  timeout_seconds: 240
  max_tool_calls: {calls}
  max_time_minutes: {args.max_time:g}
  max_turns: 200
""")
    print(f"wrote {out.relative_to(ROOT)}: {args.n} attempts + picker, max_tool_calls {calls}")


if __name__ == "__main__":
    main()
