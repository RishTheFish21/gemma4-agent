"""Check that tools/vllm_gemma4_parse.py reproduces the scorer's known tool-call failure modes."""
import multiprocessing as mp, sys, os
sys.path.insert(0, os.path.dirname(__file__))
from vllm_gemma4_parse import extract_tool_calls, _parse_gemma4_args
D = '<|"|>'

def run_with_timeout(fn, arg, secs=3):
    q = mp.Queue(); p = mp.Process(target=lambda: q.put(fn(arg))); p.start(); p.join(secs)
    if p.is_alive(): p.terminate(); return "HANG"
    return q.get()

if __name__ == "__main__":
    ok = f"<|tool_call>call:edit_file{{filepath:{D}a.py{D},new_string:{D}x = 2{D},old_string:{D}x = 1{D}}}<tool_call|>"
    print("well-formed edit  :", extract_tool_calls(ok)[1])
    # Model closes new_string with a backtick instead of the delimiter token (the reported failure):
    bad = f"<|tool_call>call:edit_file{{filepath:{D}a.py{D},new_string:{D}return `x`,old_string:{D}class A(B):\n    pass{D}}}<tool_call|>"
    print("backtick-closed   :", extract_tool_calls(bad)[1])
    one = f"<|tool_call>call:run_command{{command:{D}python3 - <<'PYEOF'\nprint(`x`)\nPYEOF{D}}}<tool_call|>"
    print("single-arg run_cmd:", extract_tool_calls(one)[1])
    mp.set_start_method("fork")
    print("array, delimited  :", run_with_timeout(_parse_gemma4_args, f'nodes:[{D}a.b[0]{D}]'))
    print("array, JSON quotes:", run_with_timeout(_parse_gemma4_args, 'nodes:["Fix list[str] handling"]'))
