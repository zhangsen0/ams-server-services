#!/usr/bin/env bash
# 采样一次写入 monitor.jsonl（由 systemd timer / crontab 每 N 分钟调用）
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
exec python3 "$DIR/api.py" sample >/dev/null 2>&1
