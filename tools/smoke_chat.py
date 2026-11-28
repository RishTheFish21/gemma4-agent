"""Smoke test: one harness-shaped chat turn through the parity proxy."""
import json, sys, time, urllib.request
URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8001/v1/chat/completions"
def fn(name, desc, props, req):
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": req}}}
S = {"type": "string"}
tools = [fn("run_command", "Run a bash command in /workspace.", {"command": S}, ["command"]),
         fn("read_file", "Read a file.", {"filepath": S, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}}, ["filepath"]),
         fn("edit_file", "Replace old_string with new_string in a file.", {"filepath": S, "old_string": S, "new_string": S}, ["filepath", "old_string", "new_string"]),
         fn("submit_patch", "Submit the patch.", {}, [])]
msgs = [{"role": "system", "content": "You fix bugs in the Python repo at /workspace. Use the tools."},
        {"role": "user", "content": "Issue: calc.add(2, 3) returns -1 instead of 5."},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"filepath": "calc.py"})}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "1: def add(a, b):\n2:     \"\"\"Return `a + b`.\"\"\"\n3:     return a - b\n"}]
body = {"model": "gemma-4-e4b-it-qat-w4a16-ct", "messages": msgs, "tools": tools, "temperature": 0.2, "top_p": 0.95,
        "max_tokens": 4096, "thinking_token_budget": 1024}
t = time.time()
r = json.loads(urllib.request.urlopen(urllib.request.Request(URL, json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=600).read())
m = r["choices"][0]["message"]
print(f"{time.time()-t:.1f}s usage={r['usage']} finish={r['choices'][0]['finish_reason']}")
print("reasoning:", (m.get("reasoning_content") or "")[:300].replace("\n", " "), "...")
print("content:", m.get("content"))
print("tool_calls:", json.dumps(m.get("tool_calls"), indent=1))
