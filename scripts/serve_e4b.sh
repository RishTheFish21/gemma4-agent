#!/usr/bin/env bash
# Serve Gemma 4 E4B (Google QAT q4_0) with llama.cpp, fronted by the vLLM-parity proxy.
# Harness/clients then use OPENAI_BASE_URL=http://127.0.0.1:8001/v1 and model gemma-4-e4b-it-qat-w4a16-ct.
set -euo pipefail
cd "$(dirname "$0")/.."
MODEL=models/gemma-4-E4B-qat/gemma-4-E4B_q4_0-it.gguf
mkdir -p runs
# 32,768 context = the scorer's max_model_len. --special keeps <|tool_call>/<|"|> in the raw text for the proxy.
llama-server -m "$MODEL" --jinja --special -c 32768 -ngl 99 --port 8080 --host 127.0.0.1 \
  > runs/llama-server.log 2>&1 &
LLAMA_PID=$!
trap 'kill $LLAMA_PID 2>/dev/null' EXIT
until curl -sf http://127.0.0.1:8080/health >/dev/null; do sleep 1; done
echo "llama-server ready (pid $LLAMA_PID)"
.venv/bin/python tools/parity_proxy.py --upstream http://127.0.0.1:8080 --port 8001 --log runs/proxy.jsonl
