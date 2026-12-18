from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Dict, List, Optional

from evoke.config import get_settings

BRIDGE_STREAM_LIMIT = 4 * 1024 * 1024


class BridgeClient:
    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        token: Optional[str] = None,
    ) -> None:
        settings = get_settings()
        self.host = host or settings.bridge_host
        self.port = port or settings.bridge_port
        self.token = token if token is not None else settings.bridge_token
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._notify_cb: Optional[Callable[[Dict[str, Any]], None]] = None
        self._reader_task: Optional[asyncio.Task[None]] = None
        self._req_lock = asyncio.Lock()
        self._pending_future: Optional[asyncio.Future[Dict[str, Any]]] = None

    async def __aenter__(self) -> "BridgeClient":
        await self.connect_bridge()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    async def _read_loop(self) -> None:
        assert self._reader is not None
        try:
            while True:
                line = await self._reader.readline()
                if not line:
                    raise ConnectionError("Bridge connection closed")
                msg = json.loads(line.decode("utf-8"))
                if "event" in msg:
                    if self._notify_cb is not None:
                        self._notify_cb(msg)
                    continue
                fut = self._pending_future
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except Exception as exc:
            fut = self._pending_future
            if fut is not None and not fut.done():
                fut.set_exception(exc)

    async def connect_bridge(self) -> None:
        if not self.token:
            raise RuntimeError("BRIDGE_TOKEN environment variable is required")
        self._reader, self._writer = await asyncio.open_connection(
            self.host, self.port, limit=BRIDGE_STREAM_LIMIT
        )
        self._reader_task = asyncio.create_task(self._read_loop())
        resp = await self._request({"cmd": "auth", "token": self.token})
        if not resp.get("ok"):
            raise RuntimeError(f"Bridge auth failed: {resp}")

    async def close(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except BaseException:
                pass
            self._reader_task = None
        if self._writer is not None:
            self._writer.close()
            try:
                await self._writer.wait_closed()
            except Exception:
                pass
            self._writer = None
            self._reader = None

    @property
    def is_connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    def set_notify_callback(self, cb: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._notify_cb = cb

    async def _request(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        assert self._writer is not None and self._reader is not None
        async with self._req_lock:
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[Dict[str, Any]] = loop.create_future()
            self._pending_future = fut
            try:
                self._writer.write(
                    (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
                )
                await self._writer.drain()
                return await fut
            finally:
                self._pending_future = None

    async def ping(self) -> Dict[str, Any]:
        return await self._request({"cmd": "ping"})

    async def get_active_window(self) -> Dict[str, Any]:
        return await asyncio.wait_for(self._request({"cmd": "active_window"}), timeout=4.0)

    async def get_host_context(self) -> Dict[str, Any]:
        return await asyncio.wait_for(self._request({"cmd": "host_context"}), timeout=5.0)

    async def get_apple_shared_status(self) -> Dict[str, Any]:
        return await asyncio.wait_for(self._request({"cmd": "apple_shared_status"}), timeout=8.0)

    async def notify_mac(self, title: str, message: str, sound: str = "Glass") -> Dict[str, Any]:
        return await asyncio.wait_for(
            self._request({"cmd": "notify_mac", "title": title, "message": message, "sound": sound}),
            timeout=5.0,
        )

    async def scan(self, timeout: float = 8.0) -> List[Dict[str, Any]]:
        resp = await self._request({"cmd": "scan", "timeout": timeout})
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error", "scan failed"))
        return list(resp.get("devices", []))

    async def connect_device(self, address: str, timeout: float = 15.0) -> Dict[str, Any]:
        resp = await self._request({"cmd": "connect", "address": address, "timeout": timeout})
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error", "connect failed"))
        return resp

    async def is_device_connected(self) -> bool:
        if not self.is_connected:
            return False
        try:
            resp = await self._request({"cmd": "is_connected"})
            return bool(resp.get("ok") and resp.get("connected"))
        except Exception:
            return False

    async def disconnect_device(self) -> None:
        await self._request({"cmd": "disconnect"})

    async def read_char(self, char_uuid: str) -> bytes:
        resp = await self._request({"cmd": "read", "char_uuid": char_uuid})
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error", "read failed"))
        return bytes.fromhex(resp["data_hex"])

    async def write_char(self, char_uuid: str, data: bytes, response: bool = False) -> None:
        resp = await self._request(
            {"cmd": "write", "char_uuid": char_uuid, "data_hex": data.hex(), "response": response}
        )
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error", "write failed"))

    async def subscribe(self, char_uuid: str) -> None:
        resp = await self._request({"cmd": "subscribe", "char_uuid": char_uuid})
        if not resp.get("ok"):
            raise RuntimeError(resp.get("error", "subscribe failed"))
