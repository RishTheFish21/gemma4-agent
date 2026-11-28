#!/bin/sh
# Download a notebook's output, retrying after dropped connections (files already complete are skipped).
# usage: sh tools/fetch_out.sh <slug> <dir> [file regex]
cd "$(dirname "$0")/.." || exit 1
slug=$1; dir=$2; pat=$3; mkdir -p "$dir"; i=0
while [ $i -lt 12 ]; do
  i=$((i+1))
  if [ -n "$pat" ]; then .venv/bin/kaggle kernels output "rishadsy/$slug" -p "$dir" -q --file-pattern "$pat" > "$dir.fetch.log" 2>&1
  else .venv/bin/kaggle kernels output "rishadsy/$slug" -p "$dir" -q > "$dir.fetch.log" 2>&1; fi
  if ! grep -q "Connection aborted\|ConnectionError\|Read timed out\|IncompleteRead\|ChunkedEncodingError" "$dir.fetch.log"; then break; fi
  sleep 5
done
echo "$slug -> $dir: $i tries, $(find "$dir" -type f | wc -l | tr -d ' ') files, $(du -sh "$dir" | cut -f1)"; tail -c 200 "$dir.fetch.log"
