"""The harness's workspace tree (agent_runner.build_workspace_tree_command) computed from a git file listing.

find . -mindepth 1 -maxdepth 3 -not -path "./.*" -not -name ".*" -not -name "*.pyc" -not -name "__pycache__"
  -not -path "*/__pycache__/*" -not -path "./*.egg-info*" -not -path "./<pruned top dir>/*"
  | awk -F/ '{print NF, $0}' | sort -n -k1,1 -k2 | head -200 | cut -d' ' -f2- | sort
Byte order (C locale), which is what the sandbox on the pod produced.
"""
import fnmatch


def tree(entries, pruned, max_lines=200):
    """entries: [[path, type], ...] with paths relative to the repository root, any depth."""
    names = {"conftest.py", "pytest.ini"}  # the harness writes both into every workspace before the agent starts
    for path, _ in entries:
        parts = path.split("/")
        for d in range(1, min(len(parts), 3) + 1):  # git lists files; directories are implied
            names.add("/".join(parts[:d]))
    keep = []
    for p in names:
        full = "./" + p; base = p.rsplit("/", 1)[-1]
        if full.startswith("./.") or base.startswith(".") or base.endswith(".pyc") or base == "__pycache__":
            continue
        if "/__pycache__/" in full or fnmatch.fnmatchcase(full, "./*.egg-info*"):
            continue
        if any(full.startswith(f"./{d}/") for d in pruned):
            continue
        keep.append(full)
    keyed = sorted(((p.count("/") + 1, p) for p in keep), key=lambda x: (x[0], x[1].encode()))
    return "\n".join(sorted((p for _, p in keyed[:max_lines]), key=lambda s: s.encode()))
