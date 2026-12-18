from __future__ import annotations

import contextlib
import json
from typing import Any, Awaitable, Callable, Dict, Optional, TypeVar

from evoke.bridge_client import BridgeClient
from evoke.config import require_band_creds
from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.state import app_state, event_bus
from evoke.utils import now_str

T = TypeVar("T")


class BandOperationError(RuntimeError):
    """Raised when communicating with the Xiaomi Band via BLE bridge fails."""


class BandManager:
    """Keeps one persistent encrypted BLE session to the band with auto-reconnect."""

    def __init__(self) -> None:
        self._session: Optional[MiBandV2Session] = None
        self.connected: bool = False
        self.last_connected_at: str = ""
        self.last_error: Optional[str] = None
        self.companion_type: Optional[int] = None
        self._event_callback: Optional[Callable[[Dict[str, Any]], Any]] = None

    def set_event_callback(self, cb: Optional[Callable[[Dict[str, Any]], Any]]) -> None:
        self._event_callback = cb
        if self._session is not None:
            self._session._event_cb = cb

    async def _open_fresh(self) -> MiBandV2Session:
        await self.close()
        uuid, key = require_band_creds()
        sess = MiBandV2Session(uuid, key, event_callback=self._event_callback)
        try:
            await sess.open()
            self._session = sess
            self.connected = True
            self.companion_type = sess.companion_type
            self.last_connected_at = now_str()
            self.last_error = None
            event_bus.broadcast(
                "band_connection",
                {"connected": True, "at": self.last_connected_at, "companion_type": self.companion_type},
            )
            return sess
        except Exception as exc:
            self.connected = False
            self.last_error = str(exc)
            event_bus.broadcast("band_connection", {"connected": False, "error": self.last_error})
            with contextlib.suppress(Exception):
                await sess.close()
            raise

    async def close(self) -> None:
        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
            self._session = None
        if self.connected:
            self.connected = False
            event_bus.broadcast("band_connection", {"connected": False})
        else:
            self.connected = False

    async def reconnect(self) -> Dict[str, Any]:
        async with app_state.ble_lock:
            await self._open_fresh()
            return {
                "ok": True,
                "connected": self.connected,
                "last_connected_at": self.last_connected_at,
            }

    async def disconnect(self) -> Dict[str, Any]:
        async with app_state.ble_lock:
            await self.close()
            return {"ok": True, "connected": False}

    async def run(self, fn: Callable[[MiBandV2Session], Awaitable[T]]) -> T:
        async with app_state.ble_lock:
            if self._session is None or not self._session.is_open:
                await self._open_fresh()
            assert self._session is not None
            try:
                return await fn(self._session)
            except (ConnectionError, TimeoutError, RuntimeError, OSError) as first_exc:
                err_s = str(first_exc)
                still_alive = (
                    isinstance(first_exc, RuntimeError)
                    and "NACK" not in err_s
                    and "Bridge" not in err_s
                    and "disconnected" not in err_s.lower()
                    and "not_connected" not in err_s.lower()
                    and "not connected" not in err_s.lower()
                    and self._session is not None
                    and self._session.is_open
                )
                if still_alive:
                    raise
                await self.close()
                try:
                    await self._open_fresh()
                    assert self._session is not None
                    return await fn(self._session)
                except Exception as retry_exc:
                    self.connected = False
                    self.last_error = str(retry_exc)
                    await self.close()
                    raise retry_exc from first_exc


band_manager = BandManager()


async def alert_band(
    title: str,
    message: str,
    level: str = "normal",
    source: str = "agent_supervisor",
    app_name: str = "Person Evoke",
) -> Dict[str, Any]:
    res = await band_manager.run(
        lambda band: band.send_alert(title=title, message=message, level=level, app_name=app_name)
    )
    db.log_action(source, f"alert:{level}", "ok", f"{title}: {message}")
    return res


async def trigger_mac_find_phone() -> None:
    try:
        async with BridgeClient() as client:
            res = await client.notify_mac(
                "手环正在找你的 Mac！",
                "小米手环 9 Pro 触发了「找手机」响铃提醒",
                "Glass",
            )
        db.log_action(
            "band_button",
            "mac_find_alert",
            "ok" if res.get("ok") else "error",
            json.dumps(res, ensure_ascii=False),
        )
    except Exception as exc:
        db.log_action("band_button", "mac_find_alert", "error", str(exc))
