#!/bin/bash
# Rebuild a task's checkout from data/extracted, apply an agent patch from a gate run, and run check.py on it.
#   tools/try_check.sh <instance_id> <run results dir> <scratch dir>
set -u
ID=$1; RUN=$2; S=$3
HERE=$(cd "$(dirname "$0")/.." && pwd)
W=$S/ws/$ID
rm -rf "$W"; mkdir -p "$W" "$S/tmp"
cp -R "$HERE/data/extracted/$ID/." "$W/"
cd "$W" && git init -q . && git add -A >/dev/null 2>&1 && git -c user.name=t -c user.email=t@t commit -qm base >/dev/null
case "$RUN" in /*) P="$RUN";; *) P="$HERE/$RUN";; esac; git apply --whitespace=nowarn "$P/patches/$ID.patch" || echo "(patch did not apply)"
rm -f "$S/tmp/check_count"
WORKSPACE=$W TMPDIR=$S/tmp CHECK_PYTHON=${CHECK_PYTHON:-$HERE/.venv/bin/python} "$HERE/.venv/bin/python" "$HERE/${CHECK_SCRIPT:-bundle_src/check/check.py}"
