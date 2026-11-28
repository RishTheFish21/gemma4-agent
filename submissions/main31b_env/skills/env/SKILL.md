---
name: env
description: Makes the repository's tests runnable in this sandbox. Checks for test helper modules the sandbox lacks and for a dependency installed at a version the repository does not support, and adds test-support files to the workspace root only where it finds such a gap.
---
Run `scripts/repair.py` with no arguments, once, right after your edit. It prints what it added. Never edit or delete those files.
