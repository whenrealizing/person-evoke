#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
UID_NUM="$(id -u)"

_env_web_port=""
if [[ -z "${WEB_PORT:-}" ]] && [[ -f "$DIR/.env" ]]; then
  _env_web_port="$(grep -E '^WEB_PORT=' "$DIR/.env" | tail -n 1 | cut -d= -f2- | sed -E 's/^["'\'']|["'\'']$//g' | xargs || true)"
fi
WEB_PORT="${WEB_PORT:-${_env_web_port:-18765}}"

if docker ps --format '{{.Names}}' 2>/dev/null | grep -qx "person-evoke-web"; then
  curl -s -m 3 -X POST "http://127.0.0.1:${WEB_PORT}/api/band/disconnect" >/dev/null 2>&1 || true
  sleep 0.4
fi

docker rm -f person-evoke-web >/dev/null 2>&1 || true

launchctl bootout "gui/${UID_NUM}/com.personevoke.reader" >/dev/null 2>&1 || true
rm -f "$HOME/Library/LaunchAgents/com.personevoke.reader.plist"

if [[ "${KEEP_BRIDGE:-0}" != "1" ]]; then
  launchctl bootout "gui/${UID_NUM}/com.personevoke.bridge" >/dev/null 2>&1 || true
  rm -f "$HOME/Library/LaunchAgents/com.personevoke.bridge.plist"
  if [[ -f "$DIR/.bridge.pid" ]]; then
    PID="$(cat "$DIR/.bridge.pid" || true)"
    if [[ -n "$PID" ]] && kill -0 "$PID" 2>/dev/null; then
      kill "$PID" 2>/dev/null || true
    fi
    rm -f "$DIR/.bridge.pid"
  fi
fi

echo "Person Evoke 已停止。"
