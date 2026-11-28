#!/bin/bash
# Runs ON the rented GPU. Builds a standalone CPython 3.12 whose site-packages mirror the Kaggle scoring image's
# `pip list` (runs/kaggle/s001/stock/host_freeze.txt, copied to /root/g4/stock/host_freeze.txt), so the harness's
# stock SubprocessManager sandboxes see the packages they see on Kaggle. GPU stacks and the harness's own wheels are
# left out: tests never import them. Packages with no wheel on PyPI are skipped and listed in skipped.txt.
set -u
D=/root/g4/stock
cd "$D"
uv python install 3.12.13 2>&1 | tail -1 || uv python install 3.12 2>&1 | tail -1
PY=$(ls -d /root/.local/share/uv/python/cpython-3.12.*-linux-x86_64-gnu/bin/python3.12 | sort -V | tail -1)
echo "python: $PY $($PY -V)"
grep -v -i -E '^(torch|tensorflow|tf[-_]|keras|nvidia-|jax|cupy|vllm|triton|xgboost|lightgbm|catboost|cudf|cuml|cugraph|cuvs|rmm|pylibcu|pylibraft|raft|dask-cud|libcu|libraft|libkvikio|librmm|libucx|ucx|opencv|spacy|en-core|bigframes|pyspark|onnx|tensorrt|flashinfer|xformers|bitsandbytes|swegemma|adk-eval-core|adk-submission|ray=|mxnet|paddle|deepspeed|llama|ctranslate2|faiss|treelite|numba-cuda|cuda-|rapids|libxgboost|pynvjitlink|nx-cugraph|dopamine|tensorboard|tensorstore|shap=|sentence-transformers|timm|ultralytics|fastai|peft|diffusers|accelerate|optax|flax|chex|orbax|dm-|gymnasium|gym=|ale-py|pygame|kaggle-environments)' host_freeze.txt | grep -v -E ' @ |^-e ' > req.txt
: > skipped.txt
sed -i -E 's/^(.*-cu12|en[-_]core.*)==.*$//; /^$/d' req.txt
for i in $(seq 1 200); do
  out=$(uv pip install --python "$PY" --break-system-packages --no-deps --only-binary :all: -q -r req.txt 2>&1) && { echo "installed after $i rounds"; break; }
  bad=$(echo "$out" | grep -o -i -E "(because |Because )?[a-z0-9_.-]+==[^ ]+ (has no wheels|was not found|has no usable wheels)|there is no version of [a-z0-9_.-]+==[^ ]+|there are no versions of [a-z0-9_.-]+|[a-z0-9_.-]+==[^ ]+ (is|was) (yanked|not found)" | grep -o -i -E "[a-z0-9_.-]+(==[^ ]+)?( |$)" | grep -v -i -E "^(because|there|is|no|version|versions|of|has|wheels|was|not|found|usable|are) ?$" | head -1 | tr -d ' ')
  if [ -z "$bad" ]; then echo "unparsed failure:"; echo "$out" | tail -15; break; fi
  name=${bad%%==*}
  echo "$bad" >> skipped.txt
  pat=$(echo "$name" | sed -E 's/[-_.]+/[-_.]+/g')  # pip freeze and uv spell names differently (en_core_web_sm)
  grep -v -i -E "^${pat}==" req.txt > req.tmp; if cmp -s req.tmp req.txt; then echo "can't drop $bad"; break; fi; mv req.tmp req.txt
done
echo "skipped: $(wc -l < skipped.txt) | kept: $(wc -l < req.txt)"
"$PY" - <<'PY'
import importlib, importlib.metadata as md
for m in ("pytest pluggy starlette pydantic pydantic_core httpx requests urllib3 pygments markdown_it attr langsmith "
          "flask orjson ujson multipart anyio typeguard IPython yaml jinja2 sqlalchemy coverage setuptools").split():
    try:
        x = importlib.import_module(m); print(f"{m:16} {getattr(x, '__version__', '?')}")
    except Exception as e:
        print(f"{m:16} MISSING {type(e).__name__}: {e}")
for m in "inline_snapshot dirty_equals trustme pytest_httpbin httpbin sqlmodel trio pytest_asyncio pytest_cov xdist pytest_mock executing mypy".split():
    try:
        importlib.import_module(m); print(f"{m:16} PRESENT (the image lacks it)")
    except Exception:
        pass
print("pytest11:", sorted(f"{e.name}={e.value}" for e in md.entry_points(group="pytest11")))
PY
echo "$PY" > python_path.txt
echo DONE
