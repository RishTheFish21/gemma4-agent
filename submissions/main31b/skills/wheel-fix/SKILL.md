---
name: wheel-fix
description: Apply a known upstream fix recovered from the pre-installed post-fix wheel.
---

# wheel-fix

Reads the task wheel cache, picks the newest wheel for the repo's package, requires that
version to be strictly newer than the checkout's, and diffs it against /workspace. Keeps
only hunks in test-relevant modules, drops version/doc/formatter noise, applies with
`git apply --3way`, reverts on failure.

stdout: `HIT <tier> <lines>` (applied), `CAP` (budget spent), `MISS <reason>` (nothing found).
Writes nothing into /workspace; the patch and the counter live in /tmp.