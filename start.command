#!/bin/bash
# 双击打开两个页面。服务没在跑就在后台启动，不会开机自启。
ROOT="$(cd "$(dirname "$0")" && pwd)"

up() {
  curl -sS -o /dev/null -m 1 "http://127.0.0.1:8765/" && \
  curl -sS -o /dev/null -m 1 "http://127.0.0.1:8766/"
}

if ! up; then
  cd "$ROOT"
  export NO_PROXY=127.0.0.1,localhost
  export no_proxy=127.0.0.1,localhost
  export HF_ENDPOINT=https://hf-mirror.com
  export PLAYWRIGHT_BROWSERS_PATH="$ROOT/.playwright-browsers"
  export ZH_SUBS_NO_OPEN=1
  nohup "$ROOT/.venv/bin/python" "$ROOT/app.py" >/tmp/zh-subtitles.log 2>&1 &
  for _ in $(seq 1 25); do
    up && break
    sleep 0.25
  done
fi

open "http://127.0.0.1:8765/" "http://127.0.0.1:8766/"
