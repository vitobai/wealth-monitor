#!/bin/sh
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
STATE_DIR="${WEALTH_MONITOR_DATA_DIR:-$HOME/.wealth-monitor}"
PID_FILE="$STATE_DIR/wealth-monitor.pid"
LOG_FILE="$STATE_DIR/wealth-monitor.log"
VENV="$STATE_DIR/venv"
URL="http://127.0.0.1:8765"

server_pid() {
  pid=""
  [ -f "$PID_FILE" ] && pid=$(sed -n '1p' "$PID_FILE")
  case "$pid" in (*[!0-9]*|'') return 1 ;; esac
  kill -0 "$pid" 2>/dev/null || return 1
  ps -p "$pid" -o command= | grep -q '[Pp]ython -m wealth_monitor\.app$' || return 1
  printf '%s\n' "$pid"
}

start() {
  mkdir -p "$STATE_DIR"
  if pid=$(server_pid); then
    echo "Wealth Monitor 已运行（PID ${pid}）"
    return
  fi
  [ -x "$VENV/bin/python" ] || setup
  /usr/bin/screen -dmS wealth-monitor /bin/sh -c \
    "cd '$ROOT' && echo \$\$ > '$PID_FILE' && exec '$VENV/bin/python' -m wealth_monitor.app >>'$LOG_FILE' 2>&1"
  count=0
  until curl -fsS "$URL/api/health" >/dev/null 2>&1; do
    count=$((count + 1))
    if [ "$count" -ge 40 ]; then
      echo "启动失败，请检查：$LOG_FILE"
      exit 1
    fi
    sleep 0.25
  done
  echo "Wealth Monitor 已启动：$URL"
}

stop() {
  pid=$(server_pid 2>/dev/null || true)
  if [ -z "$pid" ]; then
    echo "Wealth Monitor 未运行"
    return
  fi
  kill -TERM "$pid"
  count=0
  while kill -0 "$pid" 2>/dev/null; do
    count=$((count + 1))
    if [ "$count" -ge 40 ]; then
      echo "服务未在 10 秒内退出，请检查：$LOG_FILE"
      exit 1
    fi
    sleep 0.25
  done
  rm -f "$PID_FILE"
  echo "Wealth Monitor 已关闭，数据库保持不变"
}

setup() {
  mkdir -p "$STATE_DIR"
  chmod 700 "$STATE_DIR"
  python3 -m venv "$VENV"
  "$VENV/bin/python" -m pip install -e "$ROOT"
}

case "${1:-toggle}" in
  start) start ;;
  stop) stop ;;
  restart) stop; start ;;
  status) server_pid >/dev/null && echo "Wealth Monitor 运行中" || { echo "Wealth Monitor 已关闭"; exit 1; } ;;
  setup) setup ;;
  toggle)
    if server_pid >/dev/null 2>&1; then
      stop
    else
      start
      open "$URL"
    fi
    ;;
  *) echo "用法：$0 start|stop|restart|status|setup|toggle"; exit 2 ;;
esac
