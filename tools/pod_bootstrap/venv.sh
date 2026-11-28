#!/bin/bash
# Runs ON the pod. Harness + vLLM environment, built the way the Kaggle gate builds it: a working base environment
# first (dependencies resolved from PyPI), then the wheelhouse wheels forced on top with --no-deps, because the
# wheelhouse pins do not resolve together (google-adk wants starlette<1, prometheus-fastapi-instrumentator >=1).
set -e
W=/kaggle/input/datasets/metric/gemma-4-developer-agent-wheelhouse
T=/root/g4/wheelhouse; rm -rf $T; mkdir -p $T
for w in $W/*.whl; do n=$(basename $w); case "$n" in *cutlass*) continue;; esac; ln -sf $w $T/$n; done
PY=/root/g4/venv/bin/python
[ -x $PY ] || uv venv -q --python 3.12 /root/g4/venv
uv pip install --python $PY vllm==0.19.1 google-adk==1.36.1 litellm pyyaml docker cachetools networkx pandas python-dotenv rich accelerate
uv pip install --python $PY --no-deps --reinstall $T/*.whl
$PY -c "import torch, vllm, swegemma, adk_submission, litellm, yaml, google.adk; print('torch', torch.__version__, 'cuda', torch.cuda.is_available(), 'vllm', vllm.__version__)"
echo VENV_OK
