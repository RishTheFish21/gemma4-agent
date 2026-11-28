"""OpenAI-compatible proxy: llama.cpp generation + the scorer's vLLM gemma4 parsing.

Why: llama.cpp parses Gemma 4 tool calls with its own (more forgiving) parser, so local runs would hide the
failure modes the Kaggle scorer has (backtick-swallowed `old_string`, array-argument hang). This proxy asks
llama-server for the *raw* completion text (special tokens included) and parses it with a verbatim copy of
vLLM 0.19.1's gemma4 tool parser (tools/vllm_gemma4_parse.py).

Flow per /v1/chat/completions request:
  1. llama-server /apply-template  (model's own Jinja chat template, tools + enable_thinking)
  2. llama-server /completion      (raw text; server must run with --special so <|tool_call> etc. survive)
     - thinking budget: generate up to `budget` tokens of thought; if the thought did not close, force-close it
       with "<channel|>" and continue (what vLLM's thinking_token_budget does).
  3. split <|channel>thought ... <channel|> into reasoning_content, parse tool calls like vLLM.

Usage:
  llama-server -m models/.../gemma-4-E4B_q4_0-it.gguf --jinja --special -c 32768 --port 8080
  python tools/parity_proxy.py --upstream http://127.0.0.1:8080 --port 8001
  OPENAI_BASE_URL=http://127.0.0.1:8001/v1 swegemma eval ...
Array-argument hangs are reproduced as a hang (bounded by --parse-timeout, then a 500), like the scorer.
"""
import argparse
import json
import multiprocessing as mp
import os
import sys
import time
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from vllm_gemma4_parse import extract_tool_calls  # noqa: E402

THOUGHT_OPEN, THOUGHT_CLOSE = "<|channel>", "<channel|>"
END_MARKERS = ("<turn|>", "<eos>", "<end_of_turn>")
ARGS = None


def post(path, body, timeout=900):
    req = urllib.request.Request(ARGS.upstream + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def _parse_worker(text, q):
    q.put(extract_tool_calls(text))


def parse_with_timeout(text):
    q = mp.Queue()
    p = mp.Process(target=_parse_worker, args=(text, q))
    p.start()
    p.join(ARGS.parse_timeout)
    if p.is_alive():
        p.terminate()
        raise TimeoutError("vLLM gemma4 parser did not return (array-argument hang, as on the scorer)")
    return q.get()


def complete(prompt, n_predict, sampling, stop=None):
    body = {"prompt": prompt, "n_predict": n_predict, "cache_prompt": True, **sampling}
    if stop:
        body["stop"] = stop
    r = post("/completion", body)
    return r["content"], r.get("tokens_evaluated", 0), r.get("tokens_predicted", 0), r.get("stop_type")


def chat(req):
    max_tokens = int(req.get("max_tokens") or req.get("max_completion_tokens") or 8192)
    kwargs = dict(req.get("chat_template_kwargs") or {})
    kwargs.setdefault("enable_thinking", True)
    tpl = {"messages": req["messages"], "chat_template_kwargs": kwargs}
    if req.get("tools"):
        tpl["tools"] = req["tools"]
    prompt = post("/apply-template", tpl)["prompt"]
    sampling = {k: req[k] for k in ("temperature", "top_p", "top_k", "seed") if req.get(k) is not None}
    budget = req.get("thinking_token_budget") or (req.get("extra_body") or {}).get("thinking_token_budget")
    budget = int(budget) if budget else ARGS.default_thinking_budget

    # After a tool response Gemma's template pre-opens the thought channel inside the prompt
    # ("...<tool_response|><|channel>thought\n"), so generation may start mid-thought.
    prefilled = prompt.rfind(THOUGHT_OPEN) > prompt.rfind(THOUGHT_CLOSE)
    head = THOUGHT_OPEN + "thought\n" if prefilled else ""
    gen, n_in, n_out = "", 0, 0
    if kwargs.get("enable_thinking") and budget and budget < max_tokens:
        # Phase 1: generate until the thought closes, at most `budget` tokens.
        txt, n_in, n_out, _ = complete(prompt, budget, sampling, stop=[THOUGHT_CLOSE])
        gen = txt
        thought_open = prefilled or THOUGHT_OPEN in gen
        if thought_open:
            gen += THOUGHT_CLOSE  # closed by the model (stop string eaten) or forced at the budget
            # Phase 2: the answer / tool call after the thought.
            txt, _, b2, _ = complete(prompt + gen, max_tokens - n_out, sampling)
            gen += txt
            n_out += b2
    else:
        gen, n_in, n_out, _ = complete(prompt, max_tokens, sampling)

    out = head + gen
    for m in END_MARKERS:
        out = out.split(m)[0]
    if out.endswith("<|tool_response>"):
        out = out[: -len("<|tool_response>")]
    reasoning = None
    if THOUGHT_OPEN in out and THOUGHT_CLOSE in out:
        pre, rest = out.split(THOUGHT_OPEN, 1)
        thought, post_text = rest.split(THOUGHT_CLOSE, 1)
        reasoning = thought.removeprefix("thought\n")
        out = pre + post_text
    content, calls = parse_with_timeout(out)
    msg = {"role": "assistant", "content": content}
    if reasoning is not None:
        msg["reasoning_content"] = reasoning
    if calls:
        msg["tool_calls"] = [{"id": "call_" + uuid.uuid4().hex[:24], "type": "function",
                              "function": {"name": n, "arguments": a}} for n, a in calls]
    finish = "tool_calls" if calls else "stop"
    if ARGS.log:
        with open(ARGS.log, "a") as f:
            f.write(json.dumps({"t": time.time(), "raw": out, "reasoning_len": len(reasoning or ""),
                                "calls": calls, "n_in": n_in, "n_out": n_out}) + "\n")
    return {"id": "chatcmpl-" + uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()),
            "model": req.get("model", "gemma"), "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": n_in, "completion_tokens": n_out, "total_tokens": n_in + n_out}}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            self._send(200, {"object": "list", "data": [{"id": m, "object": "model"} for m in ARGS.model_names]})
        else:
            self._send(200 if self.path in ("/health", "/v1/health") else 404, {"status": "ok"})

    def do_POST(self):
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if req.get("stream"):
                self._send(400, {"error": {"message": "streaming not supported by parity proxy"}})
                return
            self._send(200, chat(req))
        except Exception as e:  # surface as a server error, like vLLM would
            self._send(500, {"error": {"message": f"{type(e).__name__}: {e}"}})

    def log_message(self, *a):
        pass


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream", default="http://127.0.0.1:8080")
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument("--default-thinking-budget", type=int, default=4096)  # adk_submission 0.2.13 default
    ap.add_argument("--parse-timeout", type=float, default=10.0)
    ap.add_argument("--model-names", nargs="*", default=["gemma-4-e4b-it-qat-w4a16-ct", "gemma-4-e2b-it-qat-w4a16-ct"])
    ap.add_argument("--log", default=None, help="append one JSON line per response (raw text, parsed calls)")
    ARGS = ap.parse_args()
    mp.set_start_method("fork")
    print(f"parity proxy on :{ARGS.port} -> {ARGS.upstream}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", ARGS.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
