#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

if [[ ! -f "$DIR/.env" ]]; then
  echo "ERROR: 未找到配置文件 $DIR/.env" >&2
  echo "请先执行: cp .env.example .env && chmod 600 .env 并填写 BAND_UUID 与 BAND_AUTH_KEY。" >&2
  exit 1
fi

_env_val() {
  local key="$1" default="${2:-}" val=""
  if [[ -f "$DIR/.env" ]]; then
    val="$(grep -E "^${key}=" "$DIR/.env" | tail -n 1 | cut -d= -f2- | sed -E 's/^["'\'']|["'\'']$//g' | xargs || true)"
  fi
  printf '%s' "${val:-$default}"
}

WEB_PORT="${WEB_PORT:-$(_env_val WEB_PORT 18765)}"
BRIDGE_PORT="${BRIDGE_PORT:-$(_env_val BRIDGE_PORT 18923)}"
TZ="${TZ:-$(_env_val TZ Asia/Shanghai)}"
BAND_COMPANION_TYPE="${BAND_COMPANION_TYPE:-$(_env_val BAND_COMPANION_TYPE 1)}"

mkdir -p "$DIR/data"
UID_NUM="$(id -u)"
BRIDGE_SHA_FILE="$DIR/.bridge.sha"
CUR_BRIDGE_SHA="$(shasum -a 256 "$DIR"/host_ble_bridge/*.py | shasum -a 256 | awk '{print $1}')"
OLD_BRIDGE_SHA=""
if [[ -f "$BRIDGE_SHA_FILE" ]]; then
  OLD_BRIDGE_SHA="$(cat "$BRIDGE_SHA_FILE" 2>/dev/null || true)"
fi

REUSE_BRIDGE=0
if [[ "${FORCE_RESTART_BRIDGE:-0}" != "1" ]] && [[ -f "$DIR/.bridge.pid" ]] && [[ -s "$DIR/.bridge_token" ]]; then
  OLD_PID="$(cat "$DIR/.bridge.pid" 2>/dev/null || true)"
  if [[ -n "$OLD_PID" ]] && kill -0 "$OLD_PID" 2>/dev/null \
    && [[ "$CUR_BRIDGE_SHA" == "$OLD_BRIDGE_SHA" ]] \
    && /usr/bin/python3 -c "import socket, sys; s=socket.create_connection(('127.0.0.1', int(sys.argv[1])), 0.5); s.close()" "$BRIDGE_PORT" 2>/dev/null; then
    REUSE_BRIDGE=1
  fi
fi

if [[ "$REUSE_BRIDGE" == "1" ]]; then
  KEEP_BRIDGE=1 "$DIR/stop.sh" >/dev/null 2>&1 || true
  TOKEN="$(cat "$DIR/.bridge_token")"
  echo "  BLE Bridge: 复用现有保活进程 (PID $(cat "$DIR/.bridge.pid"))"
else
  "$DIR/stop.sh" >/dev/null 2>&1 || true
  TOKEN="$(/usr/bin/python3 -c 'import secrets; print(secrets.token_hex(24))')"
  printf '%s' "$TOKEN" > "$DIR/.bridge_token"
  chmod 600 "$DIR/.bridge_token"

  launchctl bootout "gui/${UID_NUM}/com.personevoke.bridge" >/dev/null 2>&1 || true
  rm -f "$HOME/Library/LaunchAgents/com.personevoke.bridge.plist"

  # Run in a dedicated session so closing the launcher does not end BLE sampling.
  BRIDGE_PID="$(BRIDGE_TOKEN="$TOKEN" BRIDGE_PORT="$BRIDGE_PORT" /usr/bin/python3 - "$DIR" <<'PYBRIDGE'
from pathlib import Path
import subprocess
import sys

root = Path(sys.argv[1])
bridge = root / "host_ble_bridge"
with (root / ".bridge.log").open("wb") as log:
    proc = subprocess.Popen(
        [str(bridge / ".venv/bin/python"), str(bridge / "ble_bridge.py")],
        stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
    )
print(proc.pid)
PYBRIDGE
)"
  echo "$BRIDGE_PID" > "$DIR/.bridge.pid"
  printf '%s' "$CUR_BRIDGE_SHA" > "$BRIDGE_SHA_FILE"

  for _ in $(seq 1 20); do
    if /usr/bin/python3 -c "import socket, sys; s=socket.create_connection(('127.0.0.1', int(sys.argv[1])), 0.5); s.close()" "$BRIDGE_PORT" 2>/dev/null; then
      break
    fi
    sleep 0.25
  done

  if ! kill -0 "$BRIDGE_PID" 2>/dev/null; then
    echo "ERROR: host BLE bridge failed to start. Check $DIR/.bridge.log"
    cat "$DIR/.bridge.log"
    exit 1
  fi
fi

# Start dedicated read-only Swift helper via LaunchAgent (only this .app ever holds FDA, if granted)
READER_BIN="$HOME/Library/Application Support/PersonEvoke/PersonEvokeReader.app/Contents/MacOS/PersonEvokeReader"
READER_PLIST="$HOME/Library/LaunchAgents/com.personevoke.reader.plist"
if [[ -x "$READER_BIN" ]]; then
  mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
  READER_LOG="$HOME/Library/Logs/personevoke_reader.log"
  : > "$READER_LOG"
  launchctl bootout "gui/${UID_NUM}/com.personevoke.reader" >/dev/null 2>&1 || true
  /usr/bin/python3 - "$READER_PLIST" "$READER_BIN" "$READER_LOG" <<'PYEOF'
import plistlib, sys

plist_path, reader_bin, reader_log = sys.argv[1:4]
data = {
    "Label": "com.personevoke.reader",
    "ProgramArguments": [reader_bin],
    "WorkingDirectory": "/tmp",
    "RunAtLoad": True,
    "StartInterval": 300,
    "StandardOutPath": reader_log,
    "StandardErrorPath": reader_log,
}
with open(plist_path, "wb") as f:
    plistlib.dump(data, f)
PYEOF
  chmod 644 "$READER_PLIST"
  launchctl bootstrap "gui/${UID_NUM}" "$READER_PLIST" >/dev/null 2>&1 || true
  echo "  Apple Reader LaunchAgent: 已启用 (PersonEvokeReader.app)"
fi

docker run -d \
  --name person-evoke-web \
  --restart unless-stopped \
  -p "127.0.0.1:${WEB_PORT}:8765" \
  -e TZ="$TZ" \
  -e PROJECT_DIR="$DIR" \
  -e BRIDGE_PORT="$BRIDGE_PORT" \
  -e BAND_COMPANION_TYPE="$BAND_COMPANION_TYPE" \
  --add-host=host.docker.internal:host-gateway \
  --env-file "$DIR/.env" \
  -e BRIDGE_TOKEN="$TOKEN" \
  -v "$DIR/data:/app/data" \
  --entrypoint python3 \
  person-evoke:latest \
  -m uvicorn evoke.app:app --host 0.0.0.0 --port 8765 >/dev/null

echo "Person Evoke 已启动："
echo "  Web 管理面板: http://127.0.0.1:${WEB_PORT}"
echo "  Bridge Token 文件: $DIR/.bridge_token"
echo "  停止服务: $DIR/stop.sh"
