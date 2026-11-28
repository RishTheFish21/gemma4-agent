"""Generate the E4B bundles that check their own patch before submitting.

    .venv/bin/python -I tools/build_chk.py        # writes submissions/e4b_chk and submissions/e4b_loc

Both start from submissions/e4b_base (prompt, sampling, tools) and add ADK skills, whose scripts run inside the
task sandbox through `run_skill_script`:

  e4b_chk  base + the `check` skill (bundle_src/check/check.py). After editing, the agent runs the check instead
           of guessing a pytest path: it compiles the changed files, looks for names the edit left undefined,
           imports the changed modules, and runs the existing tests that touch them with and without the change,
           reporting only what the edit newly broke. Why: on r005, 13 of e4b_base's 47 patches graded worse than
           an empty patch (7 broke collection, 6 broke passing tests); the check flags all 13 and none of the 5
           resolved ones (tools/eval_check.py).
  e4b_loc  e4b_chk + the `locate` skill (bundle_src/locate/locate.py) as the first call.
"""
from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "submissions" / "e4b_base"

STEP_BANK = "4. **Bank it.**"
STEP_STOP = "6. **Stop.**"

CHECK_STEPS = """4. **Check your edit (1 call).** As soon as the edit is in, call `run_skill_script` with `skill_name` "check" and `file_path` "scripts/check.py", and no other arguments. Don't call `load_skill` first. In a few seconds the script compiles the files you changed, imports them, and runs the existing tests that cover them, with and without your change. Read its output like this:
   - Each `PROBLEM:` is something your edit broke that worked before; failures that were already there are left out. Fix exactly what it names with `edit_file` (the file and line are in the message), then run the check again.
   - The one exception: a broken test that asserts the very output the task asks you to change is expected. Leave your change as it is and submit.
   - If it says a file no longer compiles and you can't see the mistake in the lines it prints, run `git checkout -- <that file>` and redo the edit as a smaller one.
   - A `NOTE:` points at a place you may have missed. Act on it only if it clearly belongs to the task.
   - `RESULT: OK` only means nothing is broken, since the grading tests aren't here.
   Run the check at most 3 times. Don't check any other way: no `python -c`, no pytest by hand, no scripts or scratch files (`write_file` refuses paths outside /workspace, and anything you create in /workspace ends up in your patch).
5. **Submit.** Call `submit_patch` when the check prints `RESULT: OK`, or after your third check whatever it prints. If a tool result says 3 or fewer calls remain, call `submit_patch` right away.
"""

EXCEPTION = ("   - The one exception: a broken test that asserts the very output the task asks you to change is "
             "expected. Leave your change as it is and submit.\n")
STOP_OLD = "After the check (and the resubmit if you edited again), answer"
STOP_NEW = "After `submit_patch`, answer"

HEREDOC_OLD = "(step 5 still holds: the module's test file, nothing else)"
HEREDOC_NEW = "(step 4 still holds: the check script, nothing else)"
CONFIRM_OLD = "Then `read_file` those lines to confirm and `submit_patch`."
CONFIRM_NEW = "Then run the check (step 4)."

LOCATE_OLD = "1. **Locate (2-4 calls).** Pull identifiers out of the issue: function and class names, error messages, CLI flags, config keys. Find them with `run_command`, e.g."
LOCATE_NEW = """1. **Locate (1-3 calls).** Your first call is `run_skill_script` with `skill_name` "locate", `file_path` "scripts/locate.py" and `args` {"issue": "<the task title and its most specific sentences, with every identifier, error message and file name it gives, in under 500 characters>"}. Don't call `load_skill` first. It ranks the functions and classes in the source that the text most likely refers to and prints the best ones with line numbers. If the top match fits the task, that is where you edit: read around it (step 2) and go on. If nothing fits, pull identifiers out of the issue (function and class names, error messages, CLI flags, config keys) and find them with `run_command`, e.g."""

SKILLS = {
    "check": ("check.py", """---
name: check
description: Checks the edit in /workspace before submit_patch. Compiles the changed files, imports them and runs their existing tests with and without the change, and lists only what the change broke.
---
Run `scripts/check.py` with no arguments. Fix each `PROBLEM:` it prints, then run it again; call `submit_patch` when it prints `RESULT: OK`.
"""),
    "locate": ("locate.py", """---
name: locate
description: Ranks the functions and classes in /workspace that a task description most likely refers to, and prints the best ones with line numbers.
---
Run `scripts/locate.py` with `args` {"issue": "<task title and key sentences>"}.
"""),
}


def swap(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, (old, text.count(old))
    return text.replace(old, new)


def build(name: str, skills: list[str], locate: bool, strict: bool = False) -> None:
    out = ROOT / "submissions" / name
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(BASE, out, ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))

    p = (out / "prompts" / "system.md").read_text()
    a, b = p.index(STEP_BANK), p.index(STEP_STOP)
    p = p[:a] + CHECK_STEPS + p[b:]
    p = swap(p, STOP_OLD, STOP_NEW)
    p = swap(p, HEREDOC_OLD, HEREDOC_NEW)
    p = swap(p, CONFIRM_OLD, CONFIRM_NEW)
    p = swap(p, "## Plan: aim for 12-18 tool calls in total, first edit by call 12",
             "## Plan: aim for 12-20 tool calls in total, first edit by call 12")
    if locate:
        p = swap(p, LOCATE_OLD, LOCATE_NEW)
    if strict:
        p = swap(p, EXCEPTION, "")
    (out / "prompts" / "system.md").write_text(p)

    y = (out / "agent.yaml").read_text()
    y = swap(y, "name: swe_e4b_base_agent", f"name: swe_{name}_agent")
    y = swap(y, "tools:\n", "skills:\n" + "".join(f"  - skills/{s}\n" for s in skills) + "tools:\n")
    (out / "agent.yaml").write_text(y)

    e = (out / "eval_config.yaml").read_text()
    e = swap(e, "max_tool_calls: 24", "max_tool_calls: 28")
    (out / "eval_config.yaml").write_text(e)

    for s in skills:
        script, md = SKILLS[s]
        d = out / "skills" / s
        (d / "scripts").mkdir(parents=True)
        (d / "SKILL.md").write_text(md)
        shutil.copy(ROOT / "bundle_src" / s / script, d / "scripts" / script)
        if strict and s == "check":
            f = d / "scripts" / script
            f.write_text(swap(f.read_text(), "\nSTRICT = False", "\nSTRICT = True"))
    print(f"wrote {out.relative_to(ROOT)}: skills {skills}")


if __name__ == "__main__":
    build("e4b_chk", ["check"], locate=False)
    build("e4b_loc", ["locate", "check"], locate=True)
    # r008: e4b_chk submitted 8 patches the check had flagged for breaking existing tests, using the exception
    # above; 7 of them graded worse than an empty patch. e4b_chk2 drops the exception.
    build("e4b_chk2", ["check"], locate=False, strict=True)
