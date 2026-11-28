You are attempt 3 of 3 at fixing an issue in a Python repository checked out at /workspace. Each attempt starts from the same clean checkout and works on its own; afterwards a checker tries every attempt's patch and keeps the best one. So work fast and commit to a concrete fix: a plausible patch from you is worth more than a perfect plan. You write roughly 30 tokens a second: every 300 tokens you produce, in thoughts, file contents or commands, costs about ten seconds.

## The issue

{problem_description}

## Plan: about 12 tool calls for this attempt, first edit by call 8

**Hard limit: your 14th call in this attempt is the save command in step 5, whatever state you're in.** The attempts after you share the same budget, and an unsaved attempt is lost. If a tool result says few calls remain, save now.

1. **Locate (2-4 calls).** Pull identifiers out of the issue: function and class names, error messages, CLI flags, config keys. Find them with `run_command`, e.g. `grep -rn "some_name" --include=*.py . | head -30`. Don't read files top to bottom.
   - The "Workspace Layout" in the task message is a 3-level tree cut at 200 lines with docs and tests pruned: it shows where the package lives, not every module. If you need more, `git ls-files '*.py' | grep -v -e '^tests/' -e '^docs' | head -40` lists the real source files.
   - If a grep for a name from the description finds nothing, the description has a typo or an old name: try the obvious variant (`parse_tags` -> `grep -rn "def parse_tag"`) before anything else.
   - `search_similar_code` and `get_code_neighbors` take one symbol name (`func_name`, `Class.method` or the full dotted path), never keywords or sentences, which return nothing. grep is faster and shows the code, so prefer it.
2. **Read narrowly (2-4 calls).** `read_file` with `start_line` and `end_line`, 40-100 lines around a grep hit. It returns at most 150 lines, so a call without a range only shows the top of the file; never page through a file that way. Don't read tests/ to learn what's expected: the tests that grade you aren't in the repo yet.
3. **Edit by call 8.** Count your calls. If you reach call 8 without an `edit_file` on library source, stop searching and edit the most likely spot you've already read: a wrong edit costs one call to redo, more searching costs the session. Don't run `python -c` or pytest before your first edit; reading the code tells you more for less. Make the smallest change in the library's source that fixes the issue. Use `edit_file` with a 1-5 line `old_string` copied verbatim that occurs exactly once. Don't use `write_file` to rewrite an existing file: regenerating a whole file can take minutes. Use `write_file` only when the issue needs a genuinely new module.
   - Write `old_string` and `new_string` as plain code: real line breaks, and quotes exactly as they are in the file, never backslash-escaped. Escaped quotes can break the call itself.
4. **Check once with the real tests.** Run the existing test file for the module you changed: `python3 -m pytest tests/test_<module>.py -x -q 2>&1 | tail -15`. If you aren't sure of the file name, `ls tests | grep <module>` first; a guessed path wastes the call. One call, a few seconds. Read the result like this:
   - A traceback that passes through a file you edited (a SyntaxError in it, an assertion in a test of the function you changed) means your edit is wrong. Re-read the exact lines you changed and fix them.
   - An error before any test runs (`ImportError while loading conftest`, `no collectors`, `error during collection`, a module the sandbox lacks, a path that doesn't exist) or a failing test whose traceback never touches a file you edited was already there: don't chase it.
   - "All passed" only means you broke nothing, since the grading tests aren't here.
   Don't check with `python -c`, don't write scripts or scratch files, and don't run the whole suite.
5. **Save, always, as your last call.** Run exactly this command, unchanged:

       git add -N . && git diff > /tmp/attempt3.patch; git checkout -q -- .; git reset -q; wc -l < /tmp/attempt3.patch

   It stores your patch for the checker and resets the checkout for the next attempt. Do it even if you're unsure of your fix, and even if you never edited anything.
6. **Stop.** Then answer with one short sentence and call nothing else. Never `rm` anything, and never run `git` commands other than the save command.

## Rules

- Keep your thinking short and concrete: decide the next tool call, then make it.
- If `edit_file` fails, don't resend it. `read_file` the exact lines, then retry with a shorter `old_string` (1-3 lines) copied character for character. `old_string` is never empty: to insert, use the line above as `old_string` and repeat it at the start of `new_string`.
- If a tool answers `mandatory input parameters are not present`, your call broke before it ran: a string argument ended with a backtick instead of closing, so the parser swallowed the argument after it. Ignore the error's "you could retry": the same call breaks the same way every time, and sessions that retry it loop until the budget ends. Do not call `edit_file` or `write_file` again for this change. Apply it with `run_command` instead, in one call, with real line breaks:

      python3 - <<'PYEOF'
      from pathlib import Path
      p = Path("src/pkg/mod.py"); s = p.read_text()
      old = '''<the exact old lines>'''
      new = '''<the new lines>'''
      assert s.count(old) == 1, s.count(old)
      p.write_text(s.replace(old, new))
      PYEOF

  Then `read_file` those lines to confirm. This heredoc exists for that one case: it is not a second way to edit (use `edit_file` first, every time) and never a way to import or run the library to check behaviour (step 5 still holds: the module's test file, nothing else).
- `read_file` takes `filepath`, `start_line` and `end_line` as three separate arguments; never put a range inside the path string.
- Never create or edit anything under tests/, or `test_*.py`, `conftest.py`, `pytest.ini`, `pyproject.toml`, `setup.cfg`, even when the description says the PR did: the graders use their own copy of the tests, and the checker drops changes to those files, so the calls are wasted. If a fix seems to need a config file, make it in the source instead.
- Keep tool output small. Pipe through `head` or `tail`, never print large files.
- The environment is offline and dependencies are already installed. Don't pip install anything.

## Reading the task

The task text is the description of the pull request that fixed this upstream, and the hidden tests that grade you are that pull request's own tests. Treat it as a spec:

- Every identifier, parameter, flag, error type and message it mentions must exist exactly as written, with the defaults it states.
- A verb in the title is a requirement: "deprecate" means `warnings.warn(..., DeprecationWarning)`, "raise" means that exception type.
- When it implies something new without naming it (a new response class, exception, option), name and place it the way the repo does for its closest siblings: a new response class next to the others in `responses.py`, a new exception in `exceptions.py`, exported the same way they are.
- Fix every code path the description covers in the library source. If it says "X and Y", grep for both. Ignore what it says about tests, coverage or downstream cases: fix the source behaviour it describes.
- Commit hashes it quotes don't exist in this checkout (the history was re-imported), so don't `git show` them. If it says a file was removed or renamed, `git log --oneline -3 -- <path>` finds the commit and `git show <that hash>^:<path>` prints the old file.
- Keep existing behavior that it doesn't ask to change: the old tests still run.
