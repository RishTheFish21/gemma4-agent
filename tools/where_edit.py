"""For each failed, non-empty patch of a gate arm: did the agent edit the file / the function the gold patch edits?
   .venv/bin/python tools/where_edit.py <tasks.jsonl> <extracted snapshots dir> <run results dir>..."""
import ast, json, os, re, sys

tasks_path, snaps, runs = sys.argv[1], sys.argv[2], [a for a in sys.argv[3:] if a != "-v"]
tasks = {json.loads(l)["instance_id"]: json.loads(l) for l in open(tasks_path)}
SKIP = re.compile(r"(^|/)tests?/|(^|/)test_|CHANGELOG|CONTRIBUTORS|(^|/)docs?(_src)?/|\.md$|\.rst$|\.toml$|\.cfg$|\.ya?ml$")

def touched(patch):
    """{file: [pre-image line numbers changed or inserted at]}"""
    out, f, ln = {}, None, 0
    for line in patch.splitlines():
        m = re.match(r"\+\+\+ (?:b/)?(\S+)", line)
        if m: f = m.group(1); continue
        m = re.match(r"@@ -(\d+)", line)
        if m: ln = int(m.group(1)); continue
        if f is None or line.startswith(("---", "diff ", "index ")): continue
        if line.startswith("-"): out.setdefault(f, []).append(ln); ln += 1
        elif line.startswith("+"): out.setdefault(f, []).append(max(ln - 1, 1))
        else: ln += 1
    return {f: v for f, v in out.items() if f.endswith(".py") and not SKIP.search(f)}

def scopes(root, f, lines):
    try: tree = ast.parse(open(os.path.join(root, f), errors="replace").read())
    except Exception: return {f + "::?"}
    spans = []
    def walk(node, q):
        for c in ast.iter_child_nodes(node):
            if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                name = q + "." + c.name if q else c.name
                spans.append((c.lineno - len(c.decorator_list), c.end_lineno, name, isinstance(c, ast.ClassDef)))
                walk(c, name)
    walk(tree, "")
    res = set()
    for ln in lines:
        best = [s for s in spans if s[0] <= ln <= s[1]]
        res.add(f + "::" + (max(best, key=lambda s: s[0])[2] if best else "<module>"))
    return res

for run in runs:
    n = same_file = same_scope = 0; rows = []
    for l in open(run + "/task_results.jsonl"):
        r = json.loads(l); iid = r["instance_id"]; pp = f"{run}/patches/{iid}.patch"
        if r["resolved"] or not os.path.exists(pp): continue
        a = touched(open(pp, errors="replace").read()); g = touched(tasks[iid]["patch"])
        if not a or not g: continue
        root = os.path.join(snaps, iid)
        sa = set().union(*(scopes(root, f, v) for f, v in a.items()))
        sg = set().union(*(scopes(root, f, v) for f, v in g.items()))
        n += 1; ff = bool(set(a) & set(g)); ss = bool(sa & sg); same_file += ff; same_scope += ss
        rows.append((iid, "file" if ff else "-", "scope" if ss else "-", len(sg), sorted(sa)[:2], sorted(sg)[:3]))
    print(f"{run}: {n} failed non-empty; same file {same_file}; same function/class scope {same_scope}")
    if "-v" in sys.argv:
        for r in rows: print("  ", *r)
