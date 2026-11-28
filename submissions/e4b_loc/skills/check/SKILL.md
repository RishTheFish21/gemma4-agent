---
name: check
description: Checks the edit in /workspace before submit_patch. Compiles the changed files, imports them and runs their existing tests with and without the change, and lists only what the change broke.
---
Run `scripts/check.py` with no arguments. Fix each `PROBLEM:` it prints, then run it again; call `submit_patch` when it prints `RESULT: OK`.
