---
name: env
description: Makes the repository's tests runnable in this sandbox. Checks for test helper modules the sandbox lacks and for a dependency installed at a version the repository does not support, and adds test-support files to the workspace root only where it finds such a gap.
---
Run `scripts/repair.py` with no arguments, once, as your first call. It prints what it added. Never edit or delete those files.
Run `scripts/lint.py` with no arguments after your edit and before `submit_patch`. It checks that the files you changed compile and import the names they use.
