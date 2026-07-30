#!/usr/bin/env bash
# 多站点批量示例：依赖环境变量里的 Key，不把 Key 写进文件
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROBE="$ROOT/scripts/probe.py"
PY="${PYTHON:-python3}"

run() {
  local name="$1"; shift
  echo "======== $name ========"
  env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u all_proxy \
    "$PY" "$PROBE" "$@"
}

# 用法示例（取消注释并填 env）：
# export MID_KEY=sk-xxx
# run mid-claude --base "https://mid.example.com" --key "$MID_KEY" --preset claude-mid --fast --cache
# run cn-main    --base "https://api.example.com" --key "$MID_KEY" --preset cn-main --fast
# run all-list   --base "https://api.example.com" --key "$MID_KEY" --all-listed --fast --cache

"$PY" "$PROBE" --list-presets
echo "编辑本脚本取消注释即可批量跑。"
