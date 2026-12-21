#!/usr/bin/env bash
# ACC 云主机接入辅助脚本（当前环境用 Pinggy 临时 HTTPS 隧道；免费隧道 60 分钟且重连会换 URL）。
# 用法：
#   deploy/cloud/doubao_mcp.sh start            # 启动隧道 + ACC OAuth MCP（如数据库不存在则初始化）
#   deploy/cloud/doubao_mcp.sh issue-token --work W-1 [--ttl-days 30]
#   deploy/cloud/doubao_mcp.sh status
#   deploy/cloud/doubao_mcp.sh stop
# 说明：token 明文只写入 $RUNTIME/connector.json（chmod 600），脚本不打印明文。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUNTIME="${ACC_CLOUD_RUNTIME:-$ROOT/cloud-run}"
LOGS="$RUNTIME/logs"
PORT="${ACC_MCP_PORT:-8765}"
AGENT="${ACC_CLOUD_AGENT:-doubao-cloud}"
DB="$RUNTIME/acc.db"
PUBLIC_URL_FILE="$RUNTIME/public_url"
CONNECTOR_FILE="$RUNTIME/connector.json"
PY="${PYTHON:-python3}"

mkdir -p "$LOGS"
chmod 700 "$RUNTIME"

pid_alive() { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }

tunnel_start() {
  if pid_alive "$RUNTIME/pinggy.pid"; then
    PUBLIC_URL="$(grep -Eo 'https://[a-zA-Z0-9.-]+\.run\.pinggy-free\.link' "$LOGS/pinggy.log" | tail -1 || true)"
    [ -n "$PUBLIC_URL" ] && return 0
  fi
  : > "$LOGS/pinggy.log"
  nohup setsid ssh -T -p 443 \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes \
    -R0:127.0.0.1:"$PORT" a.pinggy.io > "$LOGS/pinggy.log" 2>&1 &
  echo $! > "$RUNTIME/pinggy.pid"
  for _ in $(seq 1 30); do
    PUBLIC_URL="$(grep -Eo 'https://[a-zA-Z0-9.-]+\.run\.pinggy-free\.link' "$LOGS/pinggy.log" | tail -1 || true)"
    [ -n "$PUBLIC_URL" ] && break
    sleep 0.5
  done
  if [ -z "${PUBLIC_URL:-}" ]; then
    echo "Pinggy 隧道地址获取失败，查看 $LOGS/pinggy.log" >&2
    exit 1
  fi
}

acc_start() {
  local old_url=""
  [ -f "$PUBLIC_URL_FILE" ] && old_url="$(cat "$PUBLIC_URL_FILE")"
  echo "$PUBLIC_URL" > "$PUBLIC_URL_FILE"
  if pid_alive "$RUNTIME/acc-mcp.pid"; then
    local cmd
    cmd="$(tr '\0' ' ' < /proc/$(cat "$RUNTIME/acc-mcp.pid")/cmdline 2>/dev/null || true)"
    if [[ "$cmd" == *"--public-url $PUBLIC_URL"* && "$cmd" == *"--port $PORT"* ]]; then
      return 0
    fi
    kill "$(cat "$RUNTIME/acc-mcp.pid")" 2>/dev/null || true
    sleep 1
  fi
  if [ ! -f "$DB" ]; then
    ACC_DB="$DB" "$PY" "$ROOT/prototype/acc.py" init
  fi
  nohup setsid env ACC_DB="$DB" "$PY" "$ROOT/prototype/acc.py" oauth serve \
    --host 127.0.0.1 --port "$PORT" --public-url "$PUBLIC_URL" \
    > "$LOGS/acc-mcp.log" 2>&1 &
  echo $! > "$RUNTIME/acc-mcp.pid"
  for _ in $(seq 1 30); do
    if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1; then break; fi
    sleep 0.5
  done
  curl -fsS --max-time 3 "http://127.0.0.1:$PORT/healthz" >/dev/null
  if [ -n "$old_url" ] && [ "$old_url" != "$PUBLIC_URL" ] && [ -f "$CONNECTOR_FILE" ]; then
    echo "注意：公网地址已变化（$old_url -> $PUBLIC_URL），旧 token 的 resource 绑定失效。" >&2
    echo "请重新执行：$0 issue-token --work <W-id> 并把新 token 填回豆包自定义连接器请求头。" >&2
  fi
}

cmd_start() {
  tunnel_start
  acc_start
  echo "ACC 云端 MCP 已启动："
  echo "  MCP URL : $PUBLIC_URL/mcp"
  echo "  OAuth   : $PUBLIC_URL"
  echo "  数据库  : $DB"
  echo "  日志    : $LOGS"
  if [ -f "$CONNECTOR_FILE" ]; then
    echo "  凭证文件: $CONNECTOR_FILE（chmod 600；不在此处打印明文）"
  else
    echo "  尚未签发 connector token；执行：$0 issue-token --work W-1"
  fi
}

cmd_issue_token() {
  if [ ! -f "$PUBLIC_URL_FILE" ]; then
    echo "缺少 $PUBLIC_URL_FILE；请先执行 $0 start" >&2
    exit 1
  fi
  PUBLIC_URL="$(cat "$PUBLIC_URL_FILE")"
  ACC_DB="$DB" "$PY" "$ROOT/prototype/acc.py" oauth connector-token \
    --agent "$AGENT" --public-url "$PUBLIC_URL" "$@" --format json > "$CONNECTOR_FILE"
  chmod 600 "$CONNECTOR_FILE"
  "$PY" - "$CONNECTOR_FILE" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print("connector token 已签发（明文仅写入受控文件，不在终端打印）：")
for k in ("agent_id", "grant_id", "client_id", "resource", "scopes", "allowed_work_ids", "expires_at"):
    print(f"  {k}: {d[k]}")
PY
}

cmd_status() {
  echo "Runtime: $RUNTIME"
  for name in pinggy acc-mcp; do
    if pid_alive "$RUNTIME/$name.pid"; then
      echo "$name: running (pid $(cat "$RUNTIME/$name.pid"))"
    else
      echo "$name: stopped"
    fi
  done
  if [ -f "$PUBLIC_URL_FILE" ]; then
    local url; url="$(cat "$PUBLIC_URL_FILE")"
    echo "Public : $url"
    echo -n "local /healthz : "; curl -fsS --max-time 3 "http://127.0.0.1:$PORT/healthz" || echo "FAIL"
    echo
    echo -n "public /healthz: "; curl -fsS --max-time 8 "$url/healthz" || echo "FAIL"
    echo
  fi
  if [ -f "$CONNECTOR_FILE" ]; then
    "$PY" - "$CONNECTOR_FILE" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print("Credential:", d.get("agent_id"), d.get("grant_id"), "expires", d.get("expires_at"), "works", d.get("allowed_work_ids"))
PY
  fi
}

cmd_stop() {
  for name in acc-mcp pinggy; do
    if pid_alive "$RUNTIME/$name.pid"; then
      kill "$(cat "$RUNTIME/$name.pid")" 2>/dev/null || true
    fi
  done
  echo "已停止 ACC MCP 与隧道（数据库和日志保留在 $RUNTIME）。"
}

case "${1:-}" in
  start) shift; cmd_start "$@" ;;
  issue-token) shift; cmd_issue_token "$@" ;;
  status) cmd_status ;;
  stop) cmd_stop ;;
  *) echo "用法: $0 {start|issue-token [acc oauth connector-token 参数]|status|stop}" >&2; exit 2 ;;
esac