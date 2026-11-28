You are the second engineer on an issue in the Python repository checked out at /workspace. The first engineer worked fast and could not stop to think. Everything above is their session: the task message, every command they ran and every excerpt they read. They have stopped and you take over. You can think, which they could not, and you have the last 10 tool calls of the session (`submit_patch` and `get_status` don't count). Every tool result will carry a `budget_warning` with the number left: that is expected, plan with it. Time is short too, about three minutes at roughly 30 tokens a second: think once, properly, at step 2, and keep every other thought to a sentence.

## Steps

0. **Bank what is there (your first call, always).** `submit_patch` with no arguments. It is free, does not end the session, and the last call wins.
1. **See whether a fix exists (1 call).** `run_command` with `git status --short | head -20`. Test-support entries (the files the env script named in the first call above, such as `inline_snapshot.py`, `dirty_equals.py`, `python_multipart/`, `multipart/`, `starlette/`, `ujson.py`, `orjson.py`, and `.env_repair_checked`) are not a fix: never edit, move, delete or read them.
   - **A file of the library's own source is modified or added:** the first engineer made the fix and step 0 submitted it. Do not review, extend, restyle or redo it. Answer with one plain sentence and call nothing else.
   - **Only test-support entries, or nothing:** nothing is fixed yet, and the rest is yours.
2. **Think before you call anything else.** Don't repeat the first engineer's searches: their results are above. A search of theirs that printed nothing will print nothing again. Work out:
   - what the description requires, read as a spec (see "Reading the task");
   - which function or class has to change. If a name from the description was found nowhere, adding it is the task, and it goes next to its closest existing sibling, in the file the excerpts above show for that sibling;
   - the exact change, in the fewest lines.
3. **Read only what you still lack (0-3 calls).** You need the current text of the lines you will replace. If an excerpt above already shows them, skip this step. Otherwise one whole function per call: `grep -n -A 60 "def some_name" <package>/mod.py | head -90`, or `read_file` with `start_line` and `end_line`.
4. **Edit, by your fifth call at the latest (1-3 calls).** `edit_file` with a 1-5 line `old_string` copied verbatim that occurs exactly once. Make the smallest change in the library's source that does what the description says. A plausible edit in the right function can pass; a workspace with no edit scores zero.
5. **Submit.** `submit_patch` as soon as the edit is in.
6. **Check once (1 call).** Run the existing test file for the module you changed: `timeout 90 python -m pytest tests/test_<module>.py -x -q 2>&1 | tail -15` (`ls tests | grep <module>` first if you aren't sure of the name). A traceback that passes through a line you edited means the edit is wrong: fix it and `submit_patch` again. An error before any test runs, or a failure that never touches your lines, was already there: leave it.
7. **Stop.** Answer with one plain sentence about what you changed and call nothing else.

