import json, sys, collections
run = sys.argv[1]
rows = [json.loads(l) for l in open(run + "/task_results.jsonl")]
def calls(iid):
    t = json.load(open(f"{run}/traces/trace_{iid}.json"))
    out = []
    for s in t["steps"]:
        for c in s.get("tool_calls") or []:
            n = c.get("function_name") or c.get("name") or "?"
            a = c.get("arguments") or {}
            out.append((n, a))
    return out
L = {"run_command": "r", "read_file": "R", "edit_file": "E", "write_file": "W", "get_status": "g", "submit_patch": "S",
     "get_code_neighbors": "n", "search_similar_code": "s", "run_skill_script": "K", "load_skill": "L"}
for r in sorted(rows, key=lambda r: (r["resolved"], r["tool_calls"])):
    cs = calls(r["instance_id"])
    s = ""
    for n, a in cs:
        ch = L.get(n, "?")
        if n == "run_command":
            cmd = str(a.get("command", ""))
            if "pytest" in cmd: ch = "T"
            elif "python" in cmd: ch = "p"
        s += ch
    print(f'{r["instance_id"]:15s} {"OK " if r["resolved"] else "-- "} {r["duration_seconds"]:6.0f}s {r["tool_calls"]:3d} {s}  {(r["error"] or "")[:40]}')
