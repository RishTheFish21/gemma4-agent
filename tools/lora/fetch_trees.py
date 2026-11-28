"""File listings (depth <= 3) of the teacher trajectories' repository snapshots, from the GitHub trees API via `gh`.

    python fetch_trees.py data/lora/tree_pairs.json data/lora/trees

The harness shows the agent a 3-level directory tree in its first prompt; the kit's converted teacher prompts leave it
out. These listings let build_whole.py rebuild the prompt in the harness's own format. One file per snapshot:
{"repo", "sha", "truncated", "entries": [[path, "tree"|"blob"|"commit"], ...]} or {"error": ...}.
"""
import json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

pairs = json.load(open(sys.argv[1])); out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)


def one(p):
    repo, sha = p
    f = out / f"{repo.replace('/', '__')}__{sha}.json"
    if f.exists() and "error" not in f.read_text()[:40]:
        return "have"
    r = subprocess.run(["gh", "api", f"repos/{repo}/git/trees/{sha}?recursive=1"], capture_output=True, text=True)
    if r.returncode:
        f.write_text(json.dumps({"error": (r.stderr or r.stdout)[:200], "repo": repo, "sha": sha})); return "error"
    d = json.loads(r.stdout)
    ent = [[e["path"], e["type"]] for e in d.get("tree", []) if e["path"].count("/") <= 2]
    f.write_text(json.dumps({"repo": repo, "sha": sha, "truncated": bool(d.get("truncated")), "entries": ent}))
    return "truncated" if d.get("truncated") else "ok"


with ThreadPoolExecutor(6) as ex:
    res = list(ex.map(one, pairs))
print({k: res.count(k) for k in sorted(set(res))})
