#!/bin/bash
# Runs ON the pod. A separate environment for LoRA training, so the serving environment (/root/g4/venv, pinned to
# the competition wheelhouse) is never touched.
set -e
PY=/root/g4/tvenv/bin/python
[ -x $PY ] || uv venv -q --python 3.12 /root/g4/tvenv
# versions the trainer's gate run passed with on the Mac (Nov 13); torch pulls its CUDA build on the pod
uv pip install -q --python $PY accelerate==1.15.0 compressed-tensors==0.20.1 jinja2==3.1.6 peft==0.21.2 safetensors==0.8.0 torch==2.15.0 transformers==5.22.2
$PY - <<'PYEOF'
import torch, transformers, peft, compressed_tensors
from transformers import Gemma4ForCausalLM, Gemma4TextConfig  # noqa: F401
from compressed_tensors.compressors.pack_quantized import PackedQuantizationCompressor  # noqa: F401
print("torch", torch.__version__, "cuda", torch.cuda.is_available(), "transformers", transformers.__version__,
      "peft", peft.__version__, "compressed_tensors", compressed_tensors.__version__)
PYEOF
echo TVENV_OK
