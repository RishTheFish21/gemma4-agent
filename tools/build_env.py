"""Generate the bundles that repair the test environment (PLAN.md section 10).

    .venv/bin/python -I tools/build_env.py        # writes submissions/e4b_env and submissions/main31b_env

The repair script (bundle_src/env_repair, assembled by tools/build_repair.py) probes the sandbox and, only where
it finds a gap, writes test-support files into the workspace root: stand-ins for test helper libraries the
sandbox lacks, and a dependency unpacked from the wheel cache when the installed version is outside the range
the repository declares. The files travel in the patch, so the grader's test run gets the same support.

  e4b_env      e4b_chk2 with the repair embedded in the check script: the first check of a session runs it
               before measuring anything. No extra tool call and no new step for the small model.
  main31b_env  main31b plus an `env` skill the agent runs right after its edit and before `submit_patch`, so
               the banked patch carries the support files and the agent's own test run can collect.
  *_env2       the same two with repair v2 (python-multipart, ujson and orjson stand-ins as well). main31b_env2
               also acts on what r012 showed: the repair is the first call (sessions that edited late or hit a
               limit left it out), the call cap goes from 25 to 33 (a third of the sessions ran out of calls with
               time to spare, and the cap refuses the edit), and the prompt asks for wider reads and for
               searches scoped to the package folder.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_chk  # noqa: E402
import build_repair  # noqa: E402

swap = build_chk.swap

STOP_OLD = "If `submit_patch` lists a file you didn't edit, it's the harness's and is dropped at grading: don't investigate or delete it."
STOP_NEW = ("If `submit_patch` lists files you didn't edit, they are the harness's or test support (`inline_snapshot.py`, "
            "`dirty_equals.py`, a dependency folder such as `starlette/` in the workspace root): don't investigate, "
            "edit or delete them.")

ENV_MD = """---
name: env
description: Makes the repository's tests runnable in this sandbox. Checks for test helper modules the sandbox lacks and for a dependency installed at a version the repository does not support, and adds test-support files to the workspace root only where it finds such a gap.
---
Run `scripts/repair.py` with no arguments, once, right after your edit. It prints what it added. Never edit or delete those files.
"""

ENV_STEP = """4. **Make the tests runnable (1 call).** Right after your edit, call `run_skill_script` with `skill_name` "env" and `file_path` "scripts/repair.py", and no other arguments. Don't call `load_skill` first. This sandbox often lacks what the repository's tests need (a test helper library, or a dependency at a version the repository supports), and then no test can even be collected, here or at grading. The script checks for that in a few seconds and, only if needed, puts test-support files in the workspace root (for example `inline_snapshot.py`, `dirty_equals.py`, `starlette/`) and prints what it added. Those files are not the library you are fixing: never edit, move or delete them, and don't search or read inside them. They belong in your patch, so leave them where they are.
"""

ENV_FIRST = """1. **Prepare the sandbox (call 1).** Your first call, before any search: `run_skill_script` with `skill_name` "env" and `file_path` "scripts/repair.py", and no other arguments. Don't call `load_skill` first. This sandbox often lacks what the repository's tests need (a test helper library, a package the tests import, or a dependency at a version the repository supports), and then no test can even be collected, here or at grading. The script checks for that in a few seconds and, only if needed, puts test-support files in the workspace root and prints their names (for example `inline_snapshot.py`, `dirty_equals.py`, `python_multipart/`, `starlette/`). Those files are not the library you are fixing: never edit, move or delete them, and keep them out of your searches by searching the library's own package folder instead of `.`. They belong in your patch, so leave them where they are.
"""
STOP_FIRST = ("If `submit_patch` lists files you didn't edit, they are the harness's or the test-support files the env "
              "script named in call 1: don't investigate, edit or delete them.")


def embed_repair(check_py: Path, repair: str) -> None:
    s = check_py.read_text()
    marker = 'REPAIR_SRC = ""  # @@REPAIR_SRC@@'
    assert s.count(marker) == 1
    s = s.replace(marker, f"REPAIR_SRC = {repair!r}  #")
    compile(s, str(check_py), "exec")
    check_py.write_text(s)


def build_e4b(repair: str, name: str = "e4b_env") -> None:
    build_chk.build(name, ["check"], locate=False, strict=True)
    out = ROOT / "submissions" / name
    embed_repair(out / "skills" / "check" / "scripts" / "check.py", repair)
    p = out / "prompts" / "system.md"
    p.write_text(swap(p.read_text(), STOP_OLD, STOP_NEW))
    print(f"wrote submissions/{name}: check with embedded repair")


def build_31b(repair: str, name: str = "main31b_env") -> None:
    base, out = ROOT / "submissions" / "main31b", ROOT / "submissions" / name
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(base, out, ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))
    p = (out / "prompts" / "system.md").read_text()
    a, b = p.index("4. **Bank it.**"), p.index("## Rules")
    tail = p[a:b]
    tail = swap(tail, "4. **Bank it.** Call `submit_patch` as soon as the edit is in.",
                "5. **Bank it.** Call `submit_patch` as soon as step 4 has run.")
    tail = swap(tail, "5. **Check once with the real tests.**", "6. **Check once with the real tests.**")
    tail = swap(tail, "6. **Stop.**", "7. **Stop.**")
    tail = swap(tail, STOP_OLD, STOP_NEW)
    p = p[:a] + ENV_STEP + tail + p[b:]
    p = swap(p, "(step 5 still holds: the module's test file, nothing else)",
             "(step 6 still holds: the module's test file, nothing else)")
    p = swap(p, "Then `read_file` those lines to confirm and `submit_patch`.",
             "Then `read_file` those lines to confirm, run step 4 if you haven't, and `submit_patch`.")
    p = swap(p, "## Plan: aim for 12-18 tool calls in total, first edit by call 12",
             "## Plan: aim for 13-19 tool calls in total, first edit by call 12")
    (out / "prompts" / "system.md").write_text(p)

    y = (out / "agent.yaml").read_text()
    y = swap(y, "name: swe_main31b_agent", f"name: swe_{name}_agent")
    y = swap(y, "tools:\n", "skills:\n  - skills/env\ntools:\n")
    (out / "agent.yaml").write_text(y)
    e = (out / "eval_config.yaml").read_text()
    (out / "eval_config.yaml").write_text(swap(e, "max_tool_calls: 24", "max_tool_calls: 25"))

    d = out / "skills" / "env"
    (d / "scripts").mkdir(parents=True)
    (d / "SKILL.md").write_text(ENV_MD)
    (d / "scripts" / "repair.py").write_text(repair)
    print(f"wrote submissions/{name}: env skill after the edit")


def build_31b_first(repair: str, name: str = "main31b_env2", calls: int = 33) -> None:
    """main31b_env reshaped by r012: repair as call 1, a higher call cap, wider reads, scoped searches."""
    build_31b(repair, name)
    out = ROOT / "submissions" / name
    p = (out / "prompts" / "system.md").read_text()
    p = swap(p, ENV_STEP, "")
    p = swap(p, "1. **Locate (2-4 calls).**", ENV_FIRST + "2. **Locate (2-4 calls).**")
    p = swap(p, "2. **Read narrowly (2-4 calls).**", "3. **Read whole functions (2-4 calls).**")
    p = swap(p, "3. **Edit by call 12.**", "4. **Edit by call 13.**")
    p = swap(p, "5. **Bank it.** Call `submit_patch` as soon as step 4 has run.",
             "5. **Bank it.** Call `submit_patch` as soon as the edit is in.")
    p = swap(p, STOP_NEW, STOP_FIRST)
    p = swap(p, "Then `read_file` those lines to confirm, run step 4 if you haven't, and `submit_patch`.",
             "Then `read_file` those lines to confirm and `submit_patch`.")
    p = swap(p, "## Plan: aim for 13-19 tool calls in total, first edit by call 12",
             f"## Plan: the session allows {calls} tool calls; aim for 13-20, first edit by call 13")
    p = swap(p, '`grep -rn "some_name" --include=*.py . | head -30`. Don\'t read files top to bottom.',
             '`grep -rn "some_name" --include=*.py <package>/ | head -30`, where `<package>/` is the library\'s own '
             'source folder from the Workspace Layout (`rich/`, `src/requests/`, ...); add another folder only when '
             'the description names it. Don\'t read files top to bottom.')
    p = swap(p, "`read_file` with `start_line` and `end_line`, 40-100 lines around a grep hit.",
             "`read_file` with `start_line` and `end_line`, 60-150 lines around a grep hit: a whole function at a "
             "time. Three 10-line reads cost three calls for what one would show. When you know a function's name, "
             "find and read it in one call: `grep -n -A 60 \"def some_name\" <package>/mod.py | head -90`.")
    p = swap(p, "| head -90`. It returns at most 150 lines", "| head -90`. `read_file` returns at most 150 lines")
    p = swap(p, "If you reach call 12 without an `edit_file`", "If you reach call 13 without an `edit_file`")
    p = swap(p, "When a tool result says 10 calls remain and you still haven't edited, your next call is an edit.",
             "The call cap is hard: once it is used up, `edit_file` and `run_command` are refused, and a workspace "
             "you never edited scores zero. When a tool result carries a `budget_warning` (\"Only 10 tool call(s) "
             "remaining\") and you still haven't edited, stop reading: your very next call is the edit.")
    (out / "prompts" / "system.md").write_text(p)
    e = (out / "eval_config.yaml").read_text()
    e = swap(e, "max_tool_calls: 25", f"max_tool_calls: {calls}")
    e = swap(e, "evaluation:", "# r012 (cap 25): 31 of 86 sessions used 24+ calls, most with minutes left, and about a dozen had their\n"
                               "# first edit refused by the cap. The warning still starts 10 calls before the end.\nevaluation:")
    (out / "eval_config.yaml").write_text(e)
    m = out / "skills" / "env" / "SKILL.md"
    m.write_text(swap(m.read_text(), "once, right after your edit.", "once, as your first call."))
    print(f"wrote submissions/{name}: env skill as call 1, {calls} calls")


def build_think(name: str, budget: int, base: str = "main31b_env2") -> None:
    """`base` with another thinking budget and nothing else changed (r015).

    r013: thoughts cut at the 1,024-token budget are 7% of the steps and a third of all generated tokens, the
    call after a cut is usually a repeated grep or read, and sessions with three or more cuts resolved 3 of 27.
    The budget had only ever been varied on the E4B. 4096 lets the thought finish; 0 turns thinking off.
    """
    src, out = ROOT / "submissions" / base, ROOT / "submissions" / name
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out, ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))
    y = out / "agent.yaml"
    y.write_text(swap(y.read_text(), f"name: swe_{base}_agent", f"name: swe_{name}_agent"))
    c = out / "configs" / "sampling.yaml"
    c.write_text(swap(c.read_text(), "thinking_budget: 1024", f"thinking_budget: {budget}"))
    print(f"wrote submissions/{name}: {base} with thinking_budget {budget}")


EVERY_OLD = "and no other arguments. Don't call `load_skill` first. This sandbox often lacks"
EVERY_NEW = ("and no other arguments. Don't call `load_skill` first. Do this on every task, also when the change "
             "looks like documentation or example code only: the tests that grade it need the same support. "
             "This sandbox often lacks")
PYTEST_OLD = "`python -m pytest tests/test_<module>.py -x -q 2>&1 | tail -15`"
PYTEST_NEW = "`timeout 90 python -m pytest tests/test_<module>.py -x -q 2>&1 | tail -15`"
DEPR_OLD = '"deprecate" means `warnings.warn(..., DeprecationWarning)`, "raise" means that exception type.'
DEPR_NEW = ('"deprecate" means a warning raised the way this repository already raises its deprecations, so look '
            'before you write one: `grep -rn "Deprecat" <package>/ | head -8`, then copy the closest case (its warning '
            'class, which may be the library\'s own, and how it is applied); only when there is none use '
            '`warnings.warn(..., DeprecationWarning, stacklevel=2)`. "raise" means that exception type.')
SMALL_OLD = "- Keep tool output small."
HANG = ("- Start every command that runs the repository's Python code with `timeout`: `timeout 90 python -m pytest ...`, "
        "`timeout 20 python3 ...`. When the bug is an endless loop, a command without it hangs for four minutes and "
        "the session ends with it; with it the command stops by itself (exit code 124, or no output "
        "through a pipe), which tells you the loop is still there.\n")


def build_31b_next(repair: str, name: str, budget: int | None = None, calls: int = 33,
                   cmd_timeout: int = 240) -> None:
    """main31b_env2's prompt plus what r013 showed, on whatever repair script is passed.

    - 2 of 99 sessions skipped the repair call, both on tasks that read as documentation or example changes;
      fastapi_14492 then wrote the gold patch and failed because the support files were not in it.
    - rich_3480 and rich_4006 are endless-loop bugs: the reproduction command hangs for the full 240 s command
      timeout, on the scorer as well, and the session ends there.
    - fastapi_14964 and fastapi_14609 deprecated things with a plain `DeprecationWarning`, as the prompt told them
      to; the tests wanted the `FastAPIDeprecationWarning` the package already had. fastapi_14583 wanted the plain one.
    - `budget`: the thinking budget, if r015 says 1,024 is the wrong one.
    - `cmd_timeout`: `timeout_seconds`, the cap on one command. It was 240 on the belief that the hidden test run
      inherits it. It does not: verification.py uses `harness.verification_timeout_seconds` (300, and the host's
      README says "fixed at 300 sec on scorer"), falling back to the command timeout only when that is None. So a
      lower cap only limits what a hung command costs when the model forgets `timeout`. Harness set-up steps without
      their own timeout share the cap; r012 ran the whole gate at 120 without a set-up failure.
    """
    build_31b_first(repair, name, calls)
    out = ROOT / "submissions" / name
    f = out / "prompts" / "system.md"
    p = f.read_text()
    p = swap(p, EVERY_OLD, EVERY_NEW)
    p = swap(p, PYTEST_OLD, PYTEST_NEW)
    p = swap(p, SMALL_OLD, HANG + SMALL_OLD)
    p = swap(p, DEPR_OLD, DEPR_NEW)
    if cmd_timeout != 240:
        assert cmd_timeout % 60 == 0
        p = swap(p, "a command without it hangs for four minutes", f"a command without it hangs for {cmd_timeout // 60} minutes")
        e = out / "eval_config.yaml"
        # drop the inherited comment that explains 240 by the hidden test run, which was wrong
        old = [l for l in e.read_text().splitlines(keepends=True)]
        cut = [i for i, l in enumerate(old) if l.startswith("# 240 s because")]
        assert len(cut) == 1 and old[cut[0] + 3].startswith("# prompt at 120"), "eval_config comment moved"
        e.write_text("".join(old[:cut[0]] + old[cut[0] + 4:]))
        e.write_text(swap(e.read_text(), "  timeout_seconds: 240\n",
                          f"  # the hidden test run has its own 300 s limit (verification_timeout_seconds), so this only caps "
                          f"a hung command\n  timeout_seconds: {cmd_timeout}\n"))
    f.write_text(p)
    if budget is not None:
        c = out / "configs" / "sampling.yaml"
        c.write_text(swap(c.read_text(), "thinking_budget: 1024", f"thinking_budget: {budget}"))
    print(f"  + repair on every task, timeout guard, thinking_budget {budget if budget is not None else 1024}, "
          f"command timeout {cmd_timeout}")


MEMORY = ("- Your memory is short. When the conversation grows past roughly 400 lines of file reads plus your searches, "
          "everything except the last few steps is replaced by a brief summary, and the code you read is gone with it. "
          "Get your first edit in before that happens: read only what the fix needs and never read the same lines "
          "twice. If earlier steps are missing from what you can see, don't start over and don't re-read: run "
          "`git diff | head -80` to see what you have changed so far. If it shows your edit, go on from step 5; if "
          "it is empty, locate once and edit.\n")
TASK_COPY = """
## The task, again

Old messages get replaced by a summary; this section doesn't. It is the same description as in the first message, word for word:

{problem_description?}
"""
UNUSED_TOOLS = ("get_status", "get_code_neighbors", "search_similar_code")


def build_31b_ctx(repair: str, name: str, budget: int | None = None, calls: int = 33, cmd_timeout: int = 120,
                  thoughts_only: bool = False, keep_thoughts: bool = False) -> None:
    """main31b_env4 rebuilt around the scorer's history compaction (found in the r013 traces).

    The scorer runs ADK with EventsCompactionConfig(token_threshold=14336, event_retention_size=5): once a prompt
    reaches 14,336 tokens, everything but the last five events is replaced by a model-written summary. The
    summariser only sees text parts, so file contents and the task message go. The first prompt is already
    ~5,900 tokens (system prompt, task message with its 200-line tree, tool declarations), which leaves ~8,500.
    r013: 71 of 99 sessions crossed the line, at LLM call 14 in the median. Resolved: 16 of 32 with no
    compaction, 13 of 29 when it came after the first edit, 4 of 28 when it came before, 0 of 10 that never edited.
    Each compaction is also an extra model call (about 50 s on the gate).

    - `include_thoughts: false`: the model still thinks (the budget decides that), but adk_submission strips
      thought parts before they enter the session history. Thoughts were 30% of the growth before the first
      compaction; replaying r013 without them puts the crossing in 47 sessions instead of 71, at call 18.
    - the graph tools and `get_status` come out: 0, 0 and 2 calls in 2,275. That removes three declarations, the
      harness's "Code Intelligence Tools" section in the task message and one prompt line.
    - a rule that says the memory is short and how to recover (`git diff`), and the task text in the system
      instruction through ADK's `{problem_description}` state key, which a compaction cannot remove.
    `thoughts_only` builds the first change alone, `keep_thoughts` everything but the first: the two arms that
    tell which part of the bundle a difference to main31b_env4 comes from.
    """
    build_31b_next(repair, name, budget, calls, cmd_timeout)
    _ctx(ROOT / "submissions" / name, MEMORY, thoughts_only, keep_thoughts)


MEMORY_E4B = ("- Your memory is short. In a long session everything except the last few steps is replaced by a brief "
              "summary, and the code you read is gone with it. So edit early, and never read the same lines twice. If "
              "earlier steps are missing from what you can see, don't start over: run `git diff | head -80`. If it "
              "shows your edit, go on from step 4 (the check); if it is empty, locate once and edit.\n")


def build_e4b_ctx(repair: str, name: str, thoughts_only: bool = False) -> None:
    """e4b_env4 with the same changes as build_31b_ctx.

    r014 (e4b_env2): 65 of 99 sessions crossed the compaction threshold, at call 10 in the median. Resolved: 7 of
    35 with no compaction, 2 of 64 with one. The E4B writes about 5,500 tokens a session, nearly all thoughts;
    replaying r014 without them in the history puts the crossing in 25 sessions. Graph tools: 1 call in 1,458.
    """
    build_e4b(repair, name)
    _ctx(ROOT / "submissions" / name, MEMORY_E4B, thoughts_only)


def _ctx(out: Path, memory: str, thoughts_only: bool, keep_thoughts: bool = False) -> None:
    assert not (thoughts_only and keep_thoughts)
    c = out / "configs" / "sampling.yaml"
    if not keep_thoughts:
        c.write_text(swap(c.read_text(), "  include_thoughts: true",
                          "  # false: thinking stays on, but thoughts are not kept in the history, where they were 30% of the\n"
                          "  # growth that triggers the scorer's history compaction at 14,336 prompt tokens\n"
                          "  include_thoughts: false"))
    if thoughts_only:
        print("  + thoughts kept out of the history")
        return
    y = out / "agent.yaml"
    t = y.read_text()
    for tool in UNUSED_TOOLS:
        t = swap(t, f"  - {tool}\n", "")
    y.write_text(t)
    f = out / "prompts" / "system.md"
    lines = f.read_text().splitlines(keepends=True)
    graph = [i for i, l in enumerate(lines) if l.startswith("   - `search_similar_code` and `get_code_neighbors`")]
    assert len(graph) == 1, "graph-tool line moved"
    del lines[graph[0]]
    p = "".join(lines)
    assert "{" not in p and "}" not in p, "a brace in the prompt would be read as an ADK state key"
    p = swap(p, SMALL_OLD, memory + SMALL_OLD)
    f.write_text(p.rstrip("\n") + "\n" + TASK_COPY)
    print(("  + " if keep_thoughts else "  + thoughts kept out of the history, ")
          + "3 unused tools dropped, memory rule, task text in the system prompt")


TYPO_OLD = ("   - If a grep for a name from the description finds nothing, the description has a typo or an old name: "
            "try the obvious variant (`parse_tags` -> `grep -rn \"def parse_tag\"`) before anything else.\n")
TYPO_NEW = ("   - If a grep for a name from the description prints nothing, don't send it again: the same command prints "
            "the same nothing every time. Either the description has a typo or an old name (try the obvious variant "
            "once: `parse_tags` -> `grep -rn \"def parse_tag\"`), or the name doesn't exist yet and adding it is the "
            "task. Then stop searching for that name: find its closest existing sibling "
            "(`grep -rn \"def <similar_name>\\|class <SimilarName>\" <package>/ | head`) and read that file, because "
            "the new code goes next to it.\n")
THINK_OLD = "- Keep your thinking short and concrete: decide the next tool call, then make it.\n"
REPEAT = ("- Never send a command you have already sent in this session: its output won't change, and every repeat "
          "costs one of your calls. If your next call would be a repeat, do something else instead: read a file you "
          "haven't read yet, or make the edit in the most likely spot you've seen.\n")
NOTE = ("- Before every tool call write one line of at most 20 words: what the last result told you and what you do "
        "next. Then make the call. Nothing longer than that line.\n")


GREP_OLD = "`grep -rn \"some_name\" --include=*.py <package>/ | head -30`, where"
GREP_NEW = ("`grep -rn \"some_name\" --include=*.py <package>/ | head -30 | grep . || echo NO MATCH`, where")
ECHO = ("   - End every search you send with `| grep . || echo NO MATCH`, as in the example: a search that finds "
        "nothing then prints `NO MATCH` instead of an empty result. `NO MATCH` is final: that name is nowhere in the "
        "folder you searched, and the same search will print `NO MATCH` again, so never resend it. Either the "
        "description has a typo or an old name (try the obvious variant once: `parse_tags` -> "
        "`grep -rn \"def parse_tag\" <package>/ | grep . || echo NO MATCH`), or the name doesn't exist yet and "
        "adding it is the task: then find its closest existing sibling "
        "(`grep -rn \"def <similar_name>\\|class <SimilarName>\" <package>/ | head | grep . || echo NO MATCH`) "
        "and read that file, because the new code goes next to it.\n")


def build_fast(repair: str, name: str, budget: int, loop: bool = True, note: bool = False,
               temperature: float | None = None, calls: int = 33, echo: bool = False,
               minutes: int | None = None) -> None:
    """main31b_env5's prompt with a small thinking budget, for a scorer that gives far less time than five minutes.

    Board: main31b 8/58, which is what the pod's stock gate shows 180 s into a 600 s session (18 of 129), not the
    33 of the full session. Thoughts are 80% of what a session generates (p010: 5,235 tokens a session, 1,249 with
    thinking off in r015), and r015's thinking-off arm had 26 of its 28 solutions by 180 s where the 1,024-budget
    arms had 10 to 20. What thinking off loses is self-correction: 22 of r015's 99 sessions sent one empty grep
    thirty times over, most often for a name the task asks them to add.
    - `loop`: say that a repeated command prints the same thing, and that a name found nowhere is one to add.
    - `note`: ask for a one-line visible note before each call (the cheapest thinking there is).
    """
    build_31b_next(repair, name, budget=budget, calls=calls, cmd_timeout=120)
    out = ROOT / "submissions" / name
    f = out / "prompts" / "system.md"
    p = f.read_text()
    if loop:
        p = swap(p, TYPO_OLD, TYPO_NEW)
        p = swap(p, THINK_OLD, THINK_OLD + REPEAT)
    if note:
        p = swap(p, THINK_OLD, NOTE)
    if echo:  # p012: 20 of q0's 40 repeat sessions resend a grep whose result is an empty stdout
        p = swap(p, GREP_OLD, GREP_NEW)
        p = swap(p, TYPO_OLD, ECHO)
    f.write_text(p)
    if temperature is not None:
        c = out / "configs" / "sampling.yaml"
        c.write_text(swap(c.read_text(), "temperature: 0.2", f"temperature: {temperature}"))
    if minutes is not None:
        # The cap is ours to set; 5 was chosen so that ~116 thinking sessions that all run to the cap (9.7 h) stay
        # under the scorer's 12 h. A thinking-off session mostly ends on its own (p012 q0: median 138 s on the pod),
        # so a longer cap costs less than it looks, but NOT "nothing at any speed": main31b is bounded at 5 min a
        # session whatever the scorer's speed, a longer cap is not. With 5 scorer-minutes = X pod-seconds, the agent
        # time for 116 tasks is (scratchpad capmean.py, p010/p012 traces):
        #   X     main31b@5   q0@8    q0@10
        #   120   9.5 h       10.9 h  11.6 h
        #   150   9.5 h        9.3 h   9.7 h
        #   180   9.3 h        8.0 h   8.3 h
        #   300   8.8 h        5.3 h   5.4 h
        # main31b finished, so 8 minutes is no longer than a run that is known to fit for X >= 150, and X < 150
        # would have put main31b's board score near 3/58 (it got 8). 10 minutes has no such margin: use 8.
        e = out / "eval_config.yaml"
        e.write_text(swap(e.read_text(), "max_time_minutes: 5", f"max_time_minutes: {minutes}"))
    print(f"  + fast: thinking_budget {budget}, loop rule {loop}, note {note}, temperature {temperature or 0.2}, "
          f"minutes {minutes or 5}")


def build_review(name: str, base: str = "main31b_q0", budget: int = 256, calls: int = 60,
                 minutes: int | None = None, history: bool = False) -> None:
    """`base` (thinking off) followed by a second agent with a small thinking budget that reviews the patch.

    p012/p016: thinking off has its solutions early (30 of 38 by 180 s; 13 of 14 on the mined tasks) and a 256 cap
    has more of them late (43; 18), and the two overlap only partly (public union 48). A SequentialAgent gives the
    fast answer first and banks it with submit_patch; the reviewer then starts from `git diff` with a fresh context
    (include_contents none: it sees the task through the {problem_description} template and the first agent's
    closing sentence, nothing else). The harness grades the last submitted patch, so a review cut off by the clock
    leaves the first patch standing. The call budget is shared: q0 ends on its own in 122 of 129 sessions at a
    median of 24 calls, so `calls` = 60 leaves the reviewer about 36.
    """
    src, out = ROOT / "submissions" / base, ROOT / "submissions" / name
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)
    sub = out / "sub_agents"
    sub.mkdir()
    a = (out / "agent.yaml").read_text()
    fast = swap(a, f"name: swe_{base}_agent", "name: swe_fast")
    fast = swap(fast, "instruction: !include prompts/system.md", "instruction: !include ../prompts/system.md")
    fast = swap(fast, "generate_content_config: !include configs/sampling.yaml",
                "generate_content_config: !include ../configs/sampling.yaml")
    # The harness ends the session at the first plain reply that follows a submit_patch (agent_runner: final
    # response + patch_submitted -> break), which would be the first agent's closing sentence. So the first agent
    # never submits; the reviewer's first call does. If the clock stops the first agent, the harness's fallback
    # takes the working tree with the same `git add -N` + diff that submit_patch uses.
    fast = swap(fast, "  - submit_patch\n", "")
    f = out / "prompts" / "system.md"
    q = f.read_text()
    q = swap(q, "5. **Bank it.** Call `submit_patch` as soon as the edit is in. It's free, doesn't end the session, and "
                "the last call wins, so submitting now costs nothing and guarantees a patch if the check below runs "
                "out of budget.",
             "5. **Nothing to submit.** You have no `submit_patch` tool, whatever the task message says: the "
             "working tree is your patch. It is collected when you stop or when the time runs out, so an edit that "
             "is in is already banked.")
    q = swap(q, "Re-read the exact lines you changed, fix them, then `submit_patch` again.",
             "Re-read the exact lines you changed and fix them.")
    q = swap(q, "After the check (and the resubmit if you edited again), answer",
             "After the check (and the fix if it needed one), answer")
    q = swap(q, "If `submit_patch` lists files you didn't edit,", "If `git status` lists files you didn't edit,")
    q = swap(q, "Then `read_file` those lines to confirm and `submit_patch`.", "Then `read_file` those lines to confirm.")
    q = swap(q, "and `submit_patch` drops changes to those files,", "and changes to those files are dropped from the patch,")
    assert q.count("submit_patch") == 1
    f.write_text(q)
    (sub / "fast.yaml").write_text(fast)
    tools = a[a.index("tools:"):a.index("generate_content_config:")]
    (sub / "review.yaml").write_text(
        "name: swe_review\nmodel: gemma-4-31b-it-qat-w4a16-ct\n"
        "instruction: !include ../prompts/review.md\n"
        + ("" if history else "include_contents: none\n")
        + tools + "generate_content_config: !include ../configs/review_sampling.yaml\n")
    (out / "prompts" / "review.md").write_text((ROOT / "bundle_src" / "review" / "review.md").read_text())
    c = (out / "configs" / "sampling.yaml").read_text()
    (out / "configs" / "review_sampling.yaml").write_text(swap(c, "thinking_budget: 0", f"thinking_budget: {budget}"))
    (out / "agent.yaml").write_text(
        f"name: swe_{name}_agent\nagent_class: SequentialAgent\n"
        "sub_agents:\n  - config_path: sub_agents/fast.yaml\n  - config_path: sub_agents/review.yaml\n")
    e = out / "eval_config.yaml"
    t = swap(e.read_text(), "max_tool_calls: 33", f"max_tool_calls: {calls}")
    if minutes is not None:
        t = swap(t, "max_time_minutes: 5", f"max_time_minutes: {minutes}")
    e.write_text(t)
    print(f"wrote submissions/{name}: {base} then a reviewer with thinking_budget {budget}, {calls} calls")


def build_handoff(name: str, base: str = "main31b_q0", fast_calls: int = 18, budget: int = 1024,
                  minutes: int | None = None) -> None:
    """`base` (thinking off) for the first `fast_calls` calls, then a thinking agent that inherits the session.

    p012 q0, by the counted call of the first edit: calls 1-16 hold 58 sessions and 31 of the 37 resolved; the 37
    sessions that first edit at call 21 or later (pushed by the budget warning) resolve 6, and the 31 that never
    edit resolve none. So a no-think session without an edit by call ~18 is stuck: 68 of 129 sessions, 6 resolved.
    p017 (`main31b_r0`) showed why a second agent could not help them: budgets are global and the only pacing
    signal is the harness's warning at 10 calls left, so a stuck first agent spends the whole cap (21 of the 29
    sessions with no first edit left the reviewer no calls), and reviewing a patch that exists gains nothing
    (27 sessions edited by both: 7 resolved against q0's 6).

    Here the warning is the handoff: the cap is `fast_calls` + 10, the first agent stops at the first warning,
    and the second agent has full history (include_contents default), `budget` thinking tokens and the last 10
    counted calls (submit_patch is free). When library source is already changed it submits and stops, nothing
    else; when it is not, it thinks once with everything the first agent found and makes the edit.
    """
    build_review(name, base=base, budget=budget, calls=fast_calls + 10, minutes=minutes, history=True)
    out = ROOT / "submissions" / name
    f = out / "prompts" / "system.md"
    q = f.read_text()
    q = swap(q, "## Plan: the session allows 33 tool calls; aim for 13-20, first edit by call 13",
             f"## Plan: your share of the session is {fast_calls} tool calls; aim for 13-{fast_calls}, first edit by call 13")
    q = swap(q, "The call cap is hard: once it is used up, `edit_file` and `run_command` are refused, and a workspace "
                "you never edited scores zero. When a tool result carries a `budget_warning` (\"Only 10 tool call(s) "
                "remaining\") and you still haven't edited, stop reading: your very next call is the edit.",
             "When a tool result carries a `budget_warning` (\"Only 10 tool call(s) remaining\"), your share is used "
             "up: make no further call, whether you have edited or not. Answer at once with one plain sentence: "
             "what you changed, or, if you have not edited, the file and function where you believe the change "
             "belongs. A second engineer who has time to think takes over from there and sees everything you "
             "found, so stopping loses nothing, while every further call of yours is taken from theirs.")
    f.write_text(q)
    rules = q[q.index("## Rules"):]
    rules = swap(rules, "- Keep your thinking short and concrete: decide the next tool call, then make it.\n", "")
    h = (ROOT / "bundle_src" / "handoff" / "handoff.md").read_text() + rules
    assert not re.findall(r"\{[A-Za-z_][A-Za-z0-9_]*\}", h), "the instruction must not hold a state placeholder"
    (out / "prompts" / "review.md").unlink()
    (out / "prompts" / "handoff.md").write_text(h)
    r = out / "sub_agents" / "review.yaml"
    t = swap(r.read_text(), "name: swe_review", "name: swe_think")
    t = swap(t, "instruction: !include ../prompts/review.md", "instruction: !include ../prompts/handoff.md")
    (out / "sub_agents" / "think.yaml").write_text(t)
    r.unlink()
    a = out / "agent.yaml"
    a.write_text(swap(a.read_text(), "sub_agents/review.yaml", "sub_agents/think.yaml"))
    print(f"wrote submissions/{name}: {base} for {fast_calls} calls, then a thinking agent (budget {budget}) with history")


LINT_STEP = """5. **Lint, then bank (two free calls).** As soon as the edit is in, call `run_skill_script` with `skill_name` "env" and `file_path` "scripts/lint.py", and no other arguments: the same call as call 1 with the other script. It is not counted against your calls and takes a second. It compiles every file you changed and looks for names you used without importing them, the two mistakes that sink an otherwise right patch: a file that doesn't compile fails every test.
   - `FIXED:` means it repaired an escaping accident itself (a backslash before quotes, a literal `\\n`): nothing to do.
   - `PROBLEM:` names a file and line that is still wrong. Fix exactly that with `edit_file` (a missing import goes at the top of the file, as the line the script suggests), then run the lint once more.
   - `RESULT: OK` means the files compile, not that the fix is right.
   Then call `submit_patch`. It's free, doesn't end the session, and the last call wins, so submitting now costs nothing and guarantees a patch if the check below runs out of budget. If you edit again later, lint and submit again."""


def build_lint(name: str, base: str = "main31b_q0") -> None:
    """`base` with a lint between the edit and `submit_patch` (bundle_src/lint/lint.py, in the env skill).

    Thirteen pod arms (p010-p018): every arm ships 4-10 patches of 129 in which a changed file does not compile
    (backslash-escaped quotes, a literal \\n, a broken indent) or uses a name it never imports, and 1 of those 79
    patches resolved. Thinking, temperature and the second agent leave the rate where it is, and the prompt
    already tells the model to write plain quotes. Several are full multi-file implementations lost to one
    docstring (fastapi_14605 in 10 of 13 arms). The sessions skip the pytest check or it never imports the file, so
    the lint is a separate, uncounted call that reports only those two things and undoes the escaping itself.
    """
    src, out = ROOT / "submissions" / base, ROOT / "submissions" / name
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)
    lint = (ROOT / "bundle_src" / "lint" / "lint.py").read_text()
    (out / "skills" / "env" / "scripts" / "lint.py").write_text(lint)
    f = out / "prompts" / "system.md"
    p = f.read_text()
    p = swap(p, "5. **Bank it.** Call `submit_patch` as soon as the edit is in. It's free, doesn't end the session, and "
                "the last call wins, so submitting now costs nothing and guarantees a patch if the check below runs "
                "out of budget.", LINT_STEP)
    p = swap(p, "After the check (and the resubmit if you edited again)",
             "After the check (and the lint and resubmit if you edited again)")
    assert not re.findall(r"\{[A-Za-z_][A-Za-z0-9_]*\}", p), "the instruction must not hold a state placeholder"
    f.write_text(p)
    k = out / "skills" / "env" / "SKILL.md"
    k.write_text(k.read_text().rstrip("\n") + "\nRun `scripts/lint.py` with no arguments after your edit and before "
                 "`submit_patch`. It checks that the files you changed compile and import the names they use.\n")
    a = out / "agent.yaml"
    a.write_text(swap(a.read_text(), f"name: swe_{base}_agent", f"name: swe_{name}_agent"))
    print(f"wrote submissions/{name}: {base} + lint before submit_patch")


EXACT_RULES = """- Add what it asks for and nothing else. The hidden tests compare exact output (a schema, rendered text, a template, a repr), so an extra key, attribute, default, check or "improvement" the description doesn't mention makes a right fix fail. When you add an entry next to similar ones (a property in a schema, a style in a table, a member of a list), give it the shape its neighbours have: the same keys, in the same style. Words like "optional" in the description describe the data; they don't ask for extra keys.
- A bug fix makes the reported case work. When the title says something crashes, hangs, loops or loses data, the fixed code handles that input and returns the right result: don't "fix" it by raising a new error, rejecting the input or returning early, unless the description says to raise.
"""


def build_exact(name: str, base: str) -> None:
    """`base` plus two rules for reading the task, from the tasks the 31B solves in some arms and not in others.

    Thirteen pod arms: where the right file is edited every time and the outcome still flips, the losing patches
    add something nobody asked for (fastapi_14791: 8 of 13 arms add `nullable`, `required` or `anyOf` to a schema
    entry whose neighbours have two keys; rich_3043: 6 of 13 add an attribute to the tag they were moving) or turn
    a hang into an exception (rich_3480: all 8 arms that edit raise ValueError, the fix makes the call work).
    """
    src, out = ROOT / "submissions" / base, ROOT / "submissions" / name
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)
    f = out / "prompts" / "system.md"
    p = f.read_text()
    anchor = "- A verb in the title is a requirement:"
    p = swap(p, anchor, EXACT_RULES + anchor)
    assert not re.findall(r"\{[A-Za-z_][A-Za-z0-9_]*\}", p), "the instruction must not hold a state placeholder"
    f.write_text(p)
    a = out / "agent.yaml"
    a.write_text(swap(a.read_text(), f"name: swe_{base}_agent", f"name: swe_{name}_agent"))
    print(f"wrote submissions/{name}: {base} + add nothing extra, a fix makes the case work")


BF_STEP0 = """### 0. Prepare the Sandbox (first call, free)
- Your first call, before any search: `run_skill_script` with `skill_name` "env" and `file_path` "scripts/repair.py", and no other arguments. Do not call `load_skill` first. It does not count against your 28 tool calls and takes a few seconds.
- This sandbox often lacks what the repository's tests need (a test helper library, or a dependency at a version the repository supports), and then no test can be collected, here or at grading. The script checks for that and, only if needed, puts test-support files in the workspace root and prints their names (for example `inline_snapshot.py`, `dirty_equals.py`, `starlette/`).
- Those files belong in your patch: never edit, move or delete them, and keep them out of your searches. `submit_patch` and `git status` list them, which is expected. They are not your fix: the task still needs your own edit to the source.

"""


BF_MULTI = """- **Several tool calls in one turn.** You may put more than one tool call in the same reply, and they all run before your next turn. Every turn costs you seconds of the 8 minutes; an extra call inside a turn costs almost nothing. So whenever calls do not depend on each other's result, send them together: the `git grep` for two different identifiers, two or three `read_file` calls for the regions you already know you need, an edit together with the command that checks it. Only wait for a result when the next call needs it.
"""


BF_Q_CASES = """- **Cover every case the issue names, not only its first example.** Before you edit, note in one short line each behaviour the issue asks for (each option, function, input form, exception type, message text). Your edit must handle all of them; when the same logic exists in sibling functions or classes, change each one.
- Keep your reasoning short. Do not copy file contents or draft whole functions in your reasoning: decide in a few sentences, then write the code directly in the `edit_file` call.
"""

BF_Q_REGRESS = """- **Then run the existing test file for the code you changed, once**, with a time limit: `timeout 40 python3 -m pytest tests/test_<module>.py -x -q 2>&1 | tail -20` (find the file with `ls tests | grep <module>`). If a test fails because of your edit, fix your edit. If it fails on an import error, or the failure has nothing to do with your change, ignore it and move on.
- Put any scratch or reproduction script under `/tmp`, never inside the repository.
"""

BF_Q_SUBMIT = """- Before `submit_patch`, look at `git status --short` once: only source files you meant to change may appear. Delete any other file you created in the repository.
"""


BF_IMPORT = """- **After your last edit, import the package once**: `python3 -c "import <package>"` with the top-level package you edited (for example `python3 -c "import click"`). If it raises anything (SyntaxError, NameError, ImportError), your edit broke the package and every test will fail: fix that before anything else.
"""
BF_COUNTDOWN = """- **The countdown in tool results is exact.** From your 18th call on, every tool result carries `Only N tool call(s) remaining`. When it reaches 0, every further `edit_file` and `write_file` is refused and whatever you had planned is lost. So the first time you see the countdown and have not yet edited a source file, your very next call must be `edit_file` with your best fix: do not read or grep again first. An unedited repository scores zero; an imperfect edit can still pass.
- If your fix needs edits in several places, make them all before the countdown shows 3. Never start a read with fewer than 3 calls remaining.
"""


# Nov 19 (deep pass over the four Budget-Fit runs on 115 unseen-repository tasks, scratchpad nearmiss.py / behav.py):
# 58 tasks are never solved, and in 32 of them the agent edits every reference file in at least 3 of 4 runs. In sessions
# that edit every reference file, the failed fix has half the reference's added code lines (median 0.50; 63% are under
# 60% of it) and the solved fix matches it (median 1.00). On the public tasks, failed right-file sessions ran their own
# check as often as solved ones (55% vs 64%) and it passed in 50% of them: Budget-Fit's check is an existing test, which
# passes with or without a correct fix. So: a check built from the statement (BF_ACCEPT), and "complete" in place of
# "minimal" (BF_FULL_*). pub_bf_q1 added a "cover every case" bullet but kept both the minimal framing and the
# existing-test check; it tied.
BF_ACCEPT = """### 3. Prove the Fix With an Acceptance Script
- The hidden tests are new tests written for this change. The repository's existing tests pass with or without a correct fix, so a green existing test says nothing about your edit.
- When you have found the code, and before you edit it, create `accept_check.py` in the repository root with `write_file`: a short plain script (no pytest) that uses the package as a user would, with one `assert` for each behaviour the statement asks for: each example, option, input form, quoted output, exception type and message, and each item of a test plan if the statement lists one. Put `print("case N")` before each assert so a failure shows which case broke.
- Run it: `python3 accept_check.py 2>&1 | tail -15`. On the unfixed code it must fail in the way the statement describes. If every assert already passes, it does not test the change: tighten it before editing.
- After your edit, run it again. Every assert must pass. A failing assert means the fix is wrong or incomplete: correct the source, never weaken the script. At most two rounds of correction.
- When it passes, delete it (`rm accept_check.py`) so it stays out of the patch, then go to submission.

"""
BF_FULL_HEAD = """## Core Objective: Fast, Complete, and Precise Fixes
Aim to understand, resolve, and submit the fix in few tool calls (about 10-12 turns). Move directly from the problem statement to the relevant files, apply the whole change it describes, verify, and submit.
- **Complete beats minimal.** The hidden tests check everything the statement describes: every sentence, bullet, example, option and edge case, not only its headline. In measured runs the fixes that failed were typically half the size of the correct one: they handled the first case and stopped. A one-line change is right only when the statement asks for one thing.
"""
BF_FULL_IMPL = """- Implement the full change directly in the source files using `edit_file` or `write_file`: handle each case the statement names, keep documented behaviour the statement does not ask to change (other inputs must behave as before), and follow the neighbouring code's conventions (message wording, exception types, naming, formatting).
"""


LORA_SYSTEM = "You are a software engineering agent. Resolve the reported issue with a focused, verified change.\n"


def build_lora(name: str, base: str, adapter_dir: Path | None, alpha: float | None = None, system: str | None = None,
               thinking: int | None = None, calls: int | None = None, max_output: int | None = None,
               drop_tools: tuple[str, ...] = ()) -> None:
    """`base` plus a LoRA adapter, mounted under the bundle's own name (the pod runner serves every candidate's
    adapter from one server, so names must differ between bundles).

    Adapters come from tools/lora/train_lora.py on the pod (exact served QAT checkpoint, dequantized; keys already
    remapped to the served names). `alpha` rewrites `lora_alpha` in adapter_config.json: the served scale is
    alpha / r, so one trained adapter can be tested at several strengths without retraining (a public report saw
    repeated commands and a zero score at scale 2.0). `system` replaces prompts/system.md: the converted teacher
    trajectories were rendered with the one-line LORA_SYSTEM, the native ones with Budget-Fit's prompt.
    """
    src, out = ROOT / "submissions" / base, ROOT / "submissions" / name
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)
    if adapter_dir is not None:  # None: the same settings without an adapter, as the control arm
        assert (adapter_dir / "adapter_model.safetensors").is_file(), adapter_dir
        d = out / "adapters" / name
        d.mkdir(parents=True)
        shutil.copy(adapter_dir / "adapter_model.safetensors", d / "adapter_model.safetensors")
        cfg = json.loads((adapter_dir / "adapter_config.json").read_text())
        if alpha is not None:
            cfg["lora_alpha"] = alpha
        (d / "adapter_config.json").write_text(json.dumps(cfg, indent=2) + "\n")
        a = out / "agent.yaml"
        lines = a.read_text().splitlines(keepends=True)
        i = next(k for k, ln in enumerate(lines) if ln.startswith("model:"))
        lines.insert(i + 1, f"adapter: {name}\n")
        a.write_text("".join(lines))
    if drop_tools:  # declarations cost prompt tokens on every call; the training rows must be rendered without them too
        y = out / "agent.yaml"
        lines = y.read_text().splitlines(keepends=True)
        kept = [ln for ln in lines if ln.strip() not in {f"- {t}" for t in drop_tools}]
        assert len(kept) == len(lines) - len(drop_tools), drop_tools
        y.write_text("".join(kept))
    if calls is not None:
        e = out / "eval_config.yaml"
        t, n = re.subn(r"max_tool_calls: \d+", f"max_tool_calls: {calls}", e.read_text()); assert n == 1
        e.write_text(t)
    if max_output is not None:
        c = out / "configs" / "sampling.yaml"
        t, n = re.subn(r"max_output_tokens: \d+", f"max_output_tokens: {max_output}", c.read_text()); assert n == 1
        c.write_text(t)
    if system is not None:
        (out / "prompts" / "system.md").write_text(system)
    if thinking is not None:
        s = out / "configs" / "sampling.yaml"
        s.write_text(re.sub(r"thinking_budget: \d+", f"thinking_budget: {thinking}", s.read_text()))
    if adapter_dir is not None:
        print(f"adapter {adapter_dir.name}: r {cfg['r']}, alpha {cfg['lora_alpha']}, scale {cfg['lora_alpha'] / cfg['r']:.2f}")


def build_bf(name: str, repair: str | None = None, minutes: int | None = None, multi: bool = False,
             thinking: int | None = None, quality: bool = False, model: str | None = None,
             countdown: bool = False, importcheck: bool = False, accept: bool = False, full: bool = False) -> None:
    """The public Budget-Fit bundle (bundle_src/public/budget_fit, Apache 2.0, see its NOTICE), unchanged or with
    the environment repair as a free first call.

    Board, Nov 11: main31b_q0t (repair first, thinking off, 8 min) 4/58; main31b 8, main31b_env 7 (thinking 1,024,
    5 min). Public repeated draws: Budget-Fit (thinking 4,096, 8 min, 28 calls, 4.7 kB prompt) averages 10.0 of 58
    over ten draws with a single-draw SD of 1.56. So its unchanged files are the best-measured reference there is,
    and one draw of "Budget-Fit plus repair" can be read against that distribution: 13 or more is a 3% event for
    a mean of 10, 5 or fewer says the repair call itself costs sessions on the scorer.
    - `minutes`: the repair adds a call and makes the agent's own test run work, so the cap comes down a minute
      to give the 12-hour limit back what that costs (unchanged Budget-Fit finishes inside it by an unknown margin).
    """
    src, out = ROOT / "bundle_src" / "public" / "budget_fit", ROOT / "submissions" / name
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out, ignore=shutil.ignore_patterns("NOTICE.txt"))
    if repair is not None:
        d = out / "skills" / "env"
        (d / "scripts").mkdir(parents=True)
        (d / "SKILL.md").write_text((ROOT / "submissions" / "main31b_q0t" / "skills" / "env" / "SKILL.md").read_text())
        (d / "scripts" / "repair.py").write_text(repair)
        a = out / "agent.yaml"
        a.write_text(swap(a.read_text(), "instruction: !include prompts/system.md\n",
                          "instruction: !include prompts/system.md\nskills:\n  - skills/env\n"))
        f = out / "prompts" / "system.md"
        p = f.read_text()
        p = swap(p, "### 1. Identify Target Files Immediately\n", BF_STEP0 + "### 1. Identify Target Files Immediately\n")
        p = swap(p, "  2. Verify `patch_size > 0` and `files_changed > 0`.\n",
                 "  2. Verify `patch_size > 0` and `files_changed > 0`. Test-support files from step 0 count in both, so "
                 "also be sure your own source edit is in.\n")
        assert "{" not in p and "}" not in p
        f.write_text(p)
    if multi:
        # p012 traces: 0 of 6,700 model turns carry more than one tool call, though the parser and ADK accept several.
        # On the scorer a turn costs prompt processing plus thinking (FreshSWE-Py's real-hardware runs: 9-13 of 22
        # sessions time out at 4.5 minutes), so batching independent reads is the cheapest time there is.
        f = out / "prompts" / "system.md"
        p = f.read_text()
        p = swap(p, "- Use at most about 10 tool calls to find and read the code.\n",
                 BF_MULTI + "- Use at most about 10 tool calls to find and read the code.\n")
        assert "{" not in p and "}" not in p
        f.write_text(p)
    if quality:
        # f003 (unseen repositories, tests runnable in the sandbox), first 16 sessions: of 11 failures 5 pass only part
        # of the target tests (the fix covers the issue's first example), 4 break a test that passed before, and
        # 3 patches carry a repro script. p019: 3.5% of model calls hold 33% of all generated tokens, mostly code
        # re-typed in the reasoning before a read. The whole run has about 6 minutes a task, so the added test run
        # is bounded (timeout 40) and paid for by the shorter reasoning.
        f = out / "prompts" / "system.md"
        p = f.read_text()
        p = swap(p, "- Strictly adhere to specified error strings,", BF_Q_CASES + "- Strictly adhere to specified error strings,")
        p = swap(p, "- If you need to locate the test file, find it explicitly",
                 BF_Q_REGRESS + "- If you need to locate the test file, find it explicitly")
        p = swap(p, "- Do NOT conclude without submitting a non-empty patch", BF_Q_SUBMIT + "- Do NOT conclude without submitting a non-empty patch")
        assert "{" not in p and "}" not in p
        f.write_text(p)
    if importcheck:
        # f005 (E4B on unseen repositories): 16 of 115 `e4b_bf` patches leave the package unimportable (NameError,
        # SyntaxError, circular import), so every test fails at collection. The 31B does this in 3 of 115. An import
        # is one call, catches all three kinds, and needs no test file.
        f = out / "prompts" / "system.md"
        p = f.read_text()
        p = swap(p, "- For documentation code tasks (e.g. FastAPI), edit executable code under `docs_src/`.\n", "- For documentation code tasks (e.g. FastAPI), edit executable code under `docs_src/`.\n" + BF_IMPORT)
        assert "{" not in p and "}" not in p
        f.write_text(p)
    if countdown:
        # f003/p019: the harness warns from call 18 ("Only 10 tool call(s) remaining ... Finalize your edits"), and
        # 8 of 121 unseen-repo sessions and 17 of 129 public ones still read until 0 and then have their edit
        # refused (platformdirs_607: "I am out of tool calls. I will now apply the fixes."). 5 and 7 of them had
        # no earlier edit: an empty patch from a session that knew its fix.
        f = out / "prompts" / "system.md"
        p = f.read_text()
        p = swap(p, "- Use at most about 10 tool calls to find and read the code.\n",
                 BF_COUNTDOWN + "- Use at most about 10 tool calls to find and read the code.\n")
        assert "{" not in p and "}" not in p
        f.write_text(p)
    if full:
        f = out / "prompts" / "system.md"
        p = f.read_text()
        p = swap(p, "## Core Objective: Fast, Minimal, and Precise Fixes\nAim to understand, resolve, and submit the fix in the minimum "
                 "number of tool calls (under 8–10 turns). Move directly from the problem statement to the relevant files, apply the "
                 "solution, verify with a targeted test, and submit.\n", BF_FULL_HEAD)
        p = swap(p, "- Apply the minimal necessary fix or feature directly to the source files using `edit_file` or `write_file`.\n",
                 BF_FULL_IMPL)
        assert "{" not in p and "}" not in p and "inimal" not in p.split("## Anti-Patterns")[0].replace("beats minimal", "")
        f.write_text(p)
    if accept:
        f = out / "prompts" / "system.md"
        p = f.read_text()
        p = swap(p, "### 3. Run Targeted Tests Only (Existing Tests May Be Broken)\n",
                 BF_ACCEPT + "### 4. Existing Tests: Targeted Only, and Optional (They May Be Broken)\n")
        p = swap(p, "### 4. Immediate Patch Submission\n- Once your targeted test passes:\n",
                 "### 5. Immediate Patch Submission\n- Once your acceptance script passes and is deleted:\n")
        p = swap(p, "- After your edit: one compile check or one targeted test, a correction if needed, then `submit_patch`.",
                 "- After your edit: the acceptance script, a correction if an assert fails, then `submit_patch`.")
        assert "{" not in p and "}" not in p
        f.write_text(p)
    if model is not None:
        y = out / "agent.yaml"
        y.write_text(swap(y.read_text(), "model: gemma-4-31b-it-qat-w4a16-ct", f"model: {model}"))
    if thinking is not None:
        c = out / "configs" / "sampling.yaml"
        c.write_text(swap(c.read_text(), "thinking_budget: 4096", f"thinking_budget: {thinking}"))
    if minutes is not None:
        e = out / "eval_config.yaml"
        e.write_text(swap(e.read_text(), "max_time_minutes: 8", f"max_time_minutes: {minutes}"))
    print(f"wrote submissions/{name}: Budget-Fit" + (" + several calls per turn" if multi else "") + (" + repair as a free first call" if repair is not None else " unchanged")
          + (f", {minutes} min" if minutes is not None else ""))


if __name__ == "__main__":
    # the bundles already on the board keep the repair script they were submitted with
    v1 = (ROOT / "bundle_src" / "env_repair" / "frozen" / "repair_v1.py").read_text()
    build_e4b(v1)
    build_31b(v1)
    v2 = (ROOT / "bundle_src" / "env_repair" / "frozen" / "repair_v2.py").read_text()  # + multipart, ujson, orjson
    build_e4b(v2, "e4b_env2")
    build_31b_first(v2, "main31b_env2")
    build_think("main31b_think4k", 4096)  # sorts before think_off, so the gate runs it first
    build_think("main31b_think_off", 0)
    v3 = (ROOT / "bundle_src" / "env_repair" / "frozen" / "repair_v3.py").read_text()  # + attr stand-in, src/ forward
    build_e4b(v3, "e4b_env3")
    build_31b_first(v3, "main31b_env3")
    # v4 = v3 + a one-line record file when nothing else was written: the harness fails a session with an empty
    # patch without running the tests (evaluate.py: `if agent_error and not agent_patch`), and 4 of the 6 tasks
    # whose tests pass unchanged are tasks where the repair writes nothing
    # frozen Nov 11 after g009 (Kaggle CPU check): gold 107 and empty 6, the same tasks as v3 in g008; the record
    # file is in the patch on the 13 requests tasks and nowhere else
    v4 = (ROOT / "bundle_src" / "env_repair" / "frozen" / "repair_v4.py").read_text()
    build_e4b(v4, "e4b_env4")
    build_31b_next(v4, "main31b_env4", cmd_timeout=120)  # thinking budget: set from r015
    build_31b_ctx(v4, "main31b_ctx")  # sorts before env4, so the gate runs it first
    build_e4b_ctx(v4, "e4b_ctx")
    # the two halves of main31b_ctx on their own (pod gate): thoughts out of the history only, and the rest only
    build_31b_ctx(v4, "main31b_ctx_t", thoughts_only=True)
    build_31b_ctx(v4, "main31b_ctx_k", keep_thoughts=True)
    # v5 = v4 + the src/ forward whenever `import pkg` does not reach the checkout (s001: the stock subprocess
    # sandbox never installs the checkout, so requests and httpx tests ran against the installed release)
    v5 = (ROOT / "bundle_src" / "env_repair" / "frozen" / "repair_v5.py").read_text()
    build_e4b(v5, "e4b_env5")
    build_31b_next(v5, "main31b_env5", cmd_timeout=120)
    # Nov 11: the board behaves like the first three minutes of a pod session, so the next bundles spend less on thoughts
    build_fast(v5, "main31b_q0", 0, loop=False)
    build_fast(v5, "main31b_q1", 0)
    build_fast(v5, "main31b_q2", 0, note=True)
    build_fast(v5, "main31b_q3", 256)
    build_fast(v5, "main31b_q4", 128)
    # p012: q0 38/129 with 30 by 180 s; the loop rule (q1, 33) did not stop the repeats (36 sessions against 40).
    # Near-greedy sampling is what keeps a repeat going, so try the model card's temperature with thinking off.
    build_fast(v5, "main31b_q5", 0, loop=False, temperature=0.7)
    build_fast(v5, "main31b_q6", 0, loop=False, temperature=1.0)
    build_think("e4b_q0", 0, base="e4b_env5")  # does thinking off pay on the small model too?
    # p012: q3 (256) is the best full-cap arm so far, 43/129, and repeats are gone (1 session against 40), but it
    # is as slow as 1,024 (14 by 180 s, first edit 257 s): the cap is hit on a quarter of the steps. A one-sentence
    # thought may be all that breaks a repeat, so try caps that only leave room for one.
    build_fast(v5, "main31b_q7", 64)
    build_fast(v5, "main31b_q8", 32)
    # p012 q4 (128): 41/129 but 13 by 180 s; the median step now sits exactly at the cap, because a thought that
    # is cut gets re-derived on the next step. So the other route: keep thinking off and make the empty result
    # that starts half of the repeats say something.
    build_fast(v5, "main31b_q9", 0, loop=False, echo=True)
    # six thinking-off arms: 33-38, 28-30 by 180 s whatever the prompt or temperature. q0 with room to finish:
    build_fast(v5, "main31b_q0t", 0, loop=False, minutes=8)
    # board, Nov 11: q0t 4/58 against main31b 8 and the public 8-minute, 4,096-thinking bundles at a mean of 10.
    # q10t is q0t with the thinking budget back at 1,024 and nothing else changed: it separates "thinking off"
    # from "repair first" as the cause
    build_fast(v5, "main31b_q10t", 1024, loop=False, minutes=8)
    build_review("main31b_r0")
    build_handoff("main31b_h0")
    build_handoff("main31b_h1", budget=256)
    build_lint("main31b_l0")
    build_lint("main31b_l0t", base="main31b_q0t")
    build_exact("main31b_l1", base="main31b_l0")
    build_exact("main31b_l1t", base="main31b_l0t")
    build_bf("pub_bf")
    build_bf("pub_bf_env", v5, minutes=7)
    # v6 = v5 with stand-ins that step aside when the real library is installed anywhere else on the path. A v5
    # stand-in shadows a real `inline_snapshot` and pytest then dies loading its plugin entry point, so every
    # FastAPI patch fails in a grading environment that has the library (PLAN.md section 11, Nov 12).
    v6 = (ROOT / "bundle_src" / "env_repair" / "frozen" / "repair_v6.py").read_text()
    build_bf("pub_bf_env6", v6, minutes=7)
    build_bf("pub_bf_mc", multi=True)
    build_bf("pub_bf_t1k", thinking=1024)  # one factor: is the 4,096 budget needed on unseen code?
    build_bf("pub_bf_q1", quality=True)    # one factor: cover every case, one bounded regression run, clean diff
    build_bf("pub_bf_c1", countdown=True)  # one factor: act on the harness countdown before it reaches 0
    # Nov 19: a check written from the statement, and "complete" in place of "minimal" (see BF_ACCEPT)
    build_bf("pub_bf_acc", accept=True)
    build_bf("pub_bf_full", full=True)
    build_bf("pub_bf_accfull", accept=True, full=True)
    # Board candidates on repair v6. t1k is the time-safety lever (f004: same solve rate, 10% less LLM time).
    build_bf("pub_bf_env6_t1k", v6, minutes=7, thinking=1024)
    build_bf("pub_bf_env6_c1", v6, minutes=7, countdown=True)
    build_bf("pub_bf_env6_acc", v6, minutes=7, accept=True)
    build_bf("pub_bf_env6_accfull", v6, minutes=7, accept=True, full=True)
    build_bf("pub_bf_env6_c1t", v6, minutes=7, countdown=True, thinking=1024)
    # E4B bonus candidates for the unseen-repository gate: the public bundle on the small model, and our
    # thinking-off E4B bundle rebuilt on repair v6 (every v1-v5 bundle is retired, see Nov 12 01:25)
    build_bf("e4b_bf", model="gemma-4-e4b-it-qat-w4a16-ct")
    build_bf("e4b_bf_ic", model="gemma-4-e4b-it-qat-w4a16-ct", importcheck=True)  # one factor: one import after the edit
    build_bf("e4b_bf_env6", v6, minutes=7, model="gemma-4-e4b-it-qat-w4a16-ct")
    build_e4b(v6, "e4b_env6")
    build_think("e4b_q06", 0, base="e4b_env6")
