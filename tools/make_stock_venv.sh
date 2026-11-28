#!/bin/sh
# A local Python 3.12 venv with the scorer image's versions of the packages the task repositories' tests use
# (tools/stock_venv_requirements.txt: the test-relevant subset of runs/kaggle/s001/stock/host_freeze.txt; what the
# image lacks, such as inline_snapshot, dirty_equals, trio and pytest-httpbin, stays absent on purpose).
# With it, `tools/tb_verify.py <task> --patch <file> --py .venv-stock/bin/python --scratch <dir> --stock` grades an
# agent patch the way the scorer's subprocess sandbox does. Checked on Nov 11 against p012 main31b_q0: all 129
# verdicts equal the pod's (38 resolved, 91 not).
#   tools/make_stock_venv.sh [dir]     default: .venv-stock in the repository root
set -e
cd "$(dirname "$0")/.."
D=${1:-.venv-stock}
uv venv --python 3.12 "$D"
uv pip install --python "$D/bin/python" -r tools/stock_venv_requirements.txt
"$D/bin/python" -c "import sys, starlette, pydantic, pytest; print(sys.version.split()[0], starlette.__version__, pydantic.__version__, pytest.__version__)"
