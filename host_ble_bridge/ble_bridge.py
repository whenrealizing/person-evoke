from __future__ import annotations

import asyncio
import hmac
import json
import os
import sys
from pathlib import Path

_BRIDGE_DIR = str(Path(__file__).resolve().parent)
if _BRIDGE_DIR not in sys.path:
    sys.path.insert(0, _BRIDGE_DIR)

from ble_manager import BleSession  # noqa: E402

BRIDGE_HOST = os.environ.get("BRIDGE_HOST", "127.0.0.1")
BRIDGE_PORT = int(os.environ.get("BRIDGE_PORT", "18923"))
BRIDGE_TOKEN = os.environ.get("BRIDGE_TOKEN", "")
BRIDGE_STREAM_LIMIT = 4 * 1024 * 1024


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    session = BleSession(writer)
    authed = False
    try:
        while True:
            raw_line = await reader.readline()
            if not raw_line:
                break
            try:
                msg = json.loads(raw_line.decode("utf-8"))
            except Exception as exc:
                await session.send({"ok": False, "error": f"invalid_json: {exc}"})
                continue

            if not authed:
                token = str(msg.get("token", ""))
                if msg.get("cmd") != "auth" or not hmac.compare_digest(token, BRIDGE_TOKEN):
                    await session.send({"ok": False, "error": "unauthorized"})
                    break
                authed = True
                await session.send({"ok": True, "authed": True})
                continue

            try:
                resp = await session.handle_command(msg)
            except Exception as exc:
                resp = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            await session.send(resp)
    finally:
        await session.disconnect()
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


async def main() -> None:
    if not BRIDGE_TOKEN:
        print("ERROR: BRIDGE_TOKEN environment variable is required.", file=sys.stderr)
        sys.exit(2)
    server = await asyncio.start_server(handle_client, BRIDGE_HOST, BRIDGE_PORT, limit=BRIDGE_STREAM_LIMIT)
    addrs = ", ".join(str(s.getsockname()) for s in (server.sockets or []))
    print(f"BLE bridge listening on {addrs}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
