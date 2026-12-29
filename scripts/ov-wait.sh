#!/bin/bash
# ov-wait.sh — OpenViking CLI 耐心退避重试包装脚本
# 解决跨网线路抖动时 Agent 把「慢/超时」误判为「失败」的问题。
#
# 用法：与原生 `ov` 命令完全一致，例如：
#   bash scripts/ov-wait.sh read viking://user/default/rules/00-索引.md
#   bash scripts/ov-wait.sh find "项目总览"
#
# 可选环境变量：
#   OV_BIN          ov 可执行文件路径（默认查找 PATH 中的 ov）
#   OV_MAX_WAIT_SEC 最大等待总秒数（默认 300 秒，即 5 分钟）

set -u
OV_BIN="${OV_BIN:-$(command -v ov || echo "$HOME/.local/bin/ov")}"
MAX_WAIT="${OV_MAX_WAIT_SEC:-300}"

if [ ! -x "$OV_BIN" ]; then
  echo "ERROR: 找不到可执行文件 ov（当前 OV_BIN=$OV_BIN）" >&2
  exit 127
fi

START=$(date +%s)
ATTEMPT=0
SLEEP_SEC=10

while true; do
  ATTEMPT=$((ATTEMPT + 1))
  OUT=$("$OV_BIN" "$@" 2>&1)
  RC=$?
  if [ "$RC" -eq 0 ]; then
    printf '%s\n' "$OUT"
    exit 0
  fi

  # 仅对连接/超时类瞬态错误重试；参数错、401/403/404 直接返回不空等
  if ! printf '%s' "$OUT" | grep -qiE "timeout|timed out|connection|refused|reset|unreachable|temporarily|502|503|504|eof"; then
    printf '%s\n' "$OUT" >&2
    exit "$RC"
  fi

  NOW=$(date +%s)
  ELAPSED=$((NOW - START))
  if [ "$ELAPSED" -ge "$MAX_WAIT" ]; then
    echo "OV 连不上，已重试 ${ATTEMPT} 次共 ${ELAPSED} 秒，最后错误：$OUT" >&2
    exit "$RC"
  fi

  echo "[ov-wait] 第 ${ATTEMPT} 次连接超时（已等 ${ELAPSED}s/${MAX_WAIT}s），${SLEEP_SEC}s 后重试..." >&2
  sleep "$SLEEP_SEC"
  [ "$SLEEP_SEC" -lt 20 ] && SLEEP_SEC=$((SLEEP_SEC + 5))
done
