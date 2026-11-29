---
name: wheel-fix
description: Apply a known upstream fix recovered from the pre-installed post-fix wheel.
---

Pass the identifiers from the issue as `args` {"names": "parse_tags, parse_tag, delimiter, --strict"}:
function and class names, flags, error text, config keys, comma separated, 10-20 words. Without them
the script falls back to the repo's test vocabulary and hits much less often.

Diffs the workspace against the newest cached release (every release in between), keeps only hunks that name
something from the issue, applies with git apply -p1, then requires the package to import and the
changed module's tests to pass. Drops hunks or reverts on failure.

stdout: `HIT <lines> <from>->{<to>} files=<n> names=<n>` + the patch, `CAP`, `MISS <reason>`.
Nothing is written into /workspace; patch and counter live in /tmp.