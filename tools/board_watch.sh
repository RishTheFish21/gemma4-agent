#!/bin/sh
# Poll the newest submission every 10 minutes and log when its status changes: gives queue + scoring time,
# which Kaggle's list doesn't show. Usage: nohup tools/board_watch.sh >/dev/null 2>&1 &
cd "$(dirname "$0")/.." || exit 1
log=runs/board/status.log
last=""
i=0
while [ $i -lt 300 ]; do
  line=$(.venv/bin/kaggle competitions submissions gemma-4-developer-agent 2>/dev/null | sed -n 3p | awk '{print $1, $NF, $(NF-1), $(NF-2)}' | cut -c1-120)
  case "$line" in *PENDING*) st=PENDING;; *COMPLETE*) st=COMPLETE;; *ERROR*) st=ERROR;; *) st="";; esac
  if [ -n "$st" ] && [ "$st" != "$last" ]; then echo "$(date -u +%Y-%m-%dT%H:%MZ) $line" >> "$log"; last=$st; fi
  [ "$st" = COMPLETE ] || [ "$st" = ERROR ] && exit 0
  i=$((i+1)); sleep 600
done
