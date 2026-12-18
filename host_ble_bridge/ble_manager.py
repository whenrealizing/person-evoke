from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, Dict, List, Optional, Set

from bleak import BleakClient, BleakScanner

from macos_host import (
    check_macos_hid_acl_conflict,
    get_apple_shared_status,
    get_macos_active_window,
    get_macos_host_context,
    notify_macos,
)

_XIAOMI_GATT_UUIDS = ("FE95", "3802", "180F", "180A", "180D", "1812")


def is_xiaomi_device(name: Optional[str], service_uuids: List[str], service_data: Dict[str, str]) -> bool:
    lname = (name or "").lower()
    if any(k in lname for k in ("xiaomi", "band", "mi smart", "mi band", "redmi")):
        return True
    for uuid in list(service_uuids) + list(service_data.keys()):
        if "fe95" in uuid.lower():
            return True
    return False


class SharedBlePool:
    """Manages a single shared CoreBluetooth / Bleak connection across bridge clients."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.address: Optional[str] = None
        self.client: Optional[BleakClient] = None
        self.services_out: List[Dict[str, Any]] = []
        self.mtu_size: int = 23
        self.notify_chars: Set[str] = set()
        self.active_session: Optional["BleSession"] = None
        self._macos_delegate: Any = None

    def get_macos_delegate(self) -> Any:
        if sys.platform != "darwin":
            return None
        if self._macos_delegate is None:
            from bleak.backends.corebluetooth.CentralManagerDelegate import CentralManagerDelegate

            self._macos_delegate = CentralManagerDelegate.alloc().init()
        return self._macos_delegate

    async def ensure_macos_delegate(self, timeout: float = 2.5) -> Any:
        delegate = self.get_macos_delegate()
        if delegate is None:
            return None
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            try:
                if int(delegate.central_manager.state()) == 5:
                    break
            except Exception:
                break
            await asyncio.sleep(0.05)
        return delegate

    def retrieve_macos_connected_device(self, address: str, delegate: Any = None) -> Any:
        if sys.platform != "darwin":
            return None
        try:
            from CoreBluetooth import CBUUID
            from bleak.backends.device import BLEDevice

            delegate = delegate or self.get_macos_delegate()
            if delegate is None:
                return None
            cbuuids = [CBUUID.UUIDWithString_(u) for u in _XIAOMI_GATT_UUIDS]
            peripherals = delegate.central_manager.retrieveConnectedPeripheralsWithServices_(cbuuids)
            target = address.upper()
            for p in peripherals or []:
                if p.identifier().UUIDString().upper() == target:
                    return BLEDevice(p.identifier().UUIDString(), p.name() or "", (p, delegate), -50)
            return None
        except Exception:
            return None

    def retrieve_macos_device(self, address: str, delegate: Any = None) -> Any:
        if sys.platform != "darwin":
            return None
        try:
            from Foundation import NSUUID
            from bleak.backends.device import BLEDevice

            nsuuid = NSUUID.alloc().initWithUUIDString_(address)
            if nsuuid is None:
                return None
            delegate = delegate or self.get_macos_delegate()
            if delegate is None:
                return None
            peripherals = delegate.central_manager.retrievePeripheralsWithIdentifiers_([nsuuid])
            if not peripherals:
                return None
            p = peripherals[0]
            return BLEDevice(p.identifier().UUIDString(), p.name() or "", (p, delegate), -127)
        except Exception:
            return None

    def retrieve_macos_connected_xiaomi(self, delegate: Any = None) -> List[Dict[str, Any]]:
        if sys.platform != "darwin":
            return []
        try:
            from CoreBluetooth import CBUUID

            delegate = delegate or self.get_macos_delegate()
            if delegate is None:
                return []
            cbuuids = [CBUUID.UUIDWithString_(u) for u in _XIAOMI_GATT_UUIDS]
            peripherals = delegate.central_manager.retrieveConnectedPeripheralsWithServices_(cbuuids)
            devices: List[Dict[str, Any]] = []
            seen: Set[str] = set()
            for p in peripherals or []:
                addr = p.identifier().UUIDString()
                key = addr.upper()
                if key in seen:
                    continue
                seen.add(key)
                name = p.name() or ""
                if not is_xiaomi_device(name, [], {}):
                    continue
                devices.append(
                    {
                        "address": addr,
                        "name": name,
                        "rssi": -50,
                        "is_xiaomi": True,
                        "service_uuids": [],
                        "service_data": {},
                        "manufacturer_data": {},
                    }
                )
            return devices
        except Exception:
            return []

    async def cleanup_client_unlocked(self) -> None:
        shared_client = self.client
        if shared_client is not None:
            for char_uuid in list(self.notify_chars):
                try:
                    await shared_client.stop_notify(char_uuid)
                except Exception:
                    pass
            try:
                if shared_client.is_connected:
                    await shared_client.disconnect()
            except Exception:
                pass
        self.address = None
        self.client = None
        self.services_out = []
        self.mtu_size = 23
        self.notify_chars = set()
        self.active_session = None


ble_pool = SharedBlePool()


class BleSession:
    def __init__(self, writer: asyncio.StreamWriter, pool: SharedBlePool = ble_pool) -> None:
        self.writer = writer
        self.pool = pool
        self.client: Optional[BleakClient] = None
        self.notify_chars: List[str] = []
        self._write_lock = asyncio.Lock()

    async def send(self, payload: Dict[str, Any]) -> None:
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        async with self._write_lock:
            self.writer.write(line)
            await self.writer.drain()

    async def disconnect(self, force_ble: bool = False) -> None:
        if self.pool.active_session is self:
            self.pool.active_session = None
        self.notify_chars.clear()
        self.client = None
        if not force_ble:
            return
        async with self.pool.lock:
            await self.pool.cleanup_client_unlocked()

    async def handle_command(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        cmd = msg.get("cmd")
        if cmd == "ping":
            return {"ok": True, "pong": True}

        if cmd == "active_window":
            return await asyncio.to_thread(get_macos_active_window)

        if cmd == "host_context":
            return await asyncio.to_thread(get_macos_host_context)

        if cmd == "apple_shared_status":
            return await asyncio.to_thread(get_apple_shared_status)

        if cmd == "notify_mac":
            return await asyncio.to_thread(
                notify_macos,
                str(msg.get("title", "Person Evoke")),
                str(msg.get("message", "")),
                str(msg.get("sound", "Glass")),
            )

        if cmd == "scan":
            timeout = float(msg.get("timeout", 8.0))
            discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
            devices: List[Dict[str, Any]] = []
            for dev, adv in discovered.values():
                service_uuids = list(adv.service_uuids or [])
                service_data = {k: v.hex() for k, v in (adv.service_data or {}).items()}
                mfg_data = {str(k): v.hex() for k, v in (adv.manufacturer_data or {}).items()}
                name = dev.name or adv.local_name
                devices.append(
                    {
                        "address": dev.address,
                        "name": name or "",
                        "rssi": adv.rssi if adv.rssi is not None else -127,
                        "is_xiaomi": is_xiaomi_device(name, service_uuids, service_data),
                        "service_uuids": service_uuids,
                        "service_data": service_data,
                        "manufacturer_data": mfg_data,
                    }
                )
            seen_addrs = {d["address"].upper() for d in devices}
            delegate = await self.pool.ensure_macos_delegate()
            for dev_info in self.pool.retrieve_macos_connected_xiaomi(delegate):
                if dev_info["address"].upper() not in seen_addrs:
                    devices.append(dev_info)
                    seen_addrs.add(dev_info["address"].upper())
            devices.sort(key=lambda d: (d["is_xiaomi"], d["rssi"]), reverse=True)
            return {"ok": True, "devices": devices}

        if cmd == "connect":
            address = str(msg["address"])
            timeout = float(msg.get("timeout", 15.0))
            async with self.pool.lock:
                shared_client = self.pool.client
                shared_addr = self.pool.address or ""
                if (
                    shared_client is not None
                    and shared_client.is_connected
                    and shared_addr.upper() == address.upper()
                ):
                    self.pool.active_session = self
                    self.client = shared_client
                    self.notify_chars = list(self.pool.notify_chars)
                    return {
                        "ok": True,
                        "address": address,
                        "connected": True,
                        "mtu_size": int(self.pool.mtu_size or 23),
                        "services": list(self.pool.services_out),
                        "reused": True,
                    }

                if shared_client is not None:
                    await self.pool.cleanup_client_unlocked()

                device = None
                if sys.platform == "darwin":
                    delegate = await self.pool.ensure_macos_delegate()
                    device = self.pool.retrieve_macos_connected_device(address, delegate)
                    if device is None:
                        device = await BleakScanner.find_device_by_address(address, timeout=min(timeout, 4.0))
                    if device is None:
                        device = self.pool.retrieve_macos_device(address, delegate)
                client = BleakClient(device if device is not None else address, timeout=timeout)
                try:
                    await client.connect()
                except asyncio.TimeoutError as exc:
                    if await asyncio.to_thread(check_macos_hid_acl_conflict):
                        raise TimeoutError(
                            f"Connection to {address} timed out because macOS Bluetooth Settings is holding Classic <HID ACL> instead of <HID BLE>. Disconnect the band in macOS Bluetooth Settings and trigger BLE advertising on the band."
                        ) from exc
                    raise TimeoutError(
                        f"Connection to {address} timed out after {timeout}s (device may be connected to another phone or out of range)"
                    ) from exc

                services_out: List[Dict[str, Any]] = []
                for svc in client.services:
                    chars_out = [
                        {"uuid": ch.uuid, "description": ch.description, "properties": list(ch.properties)}
                        for ch in svc.characteristics
                    ]
                    services_out.append(
                        {"uuid": svc.uuid, "description": svc.description, "characteristics": chars_out}
                    )
                mtu_size = int(getattr(client, "mtu_size", 23) or 23)
                self.pool.address = address
                self.pool.client = client
                self.pool.services_out = services_out
                self.pool.mtu_size = mtu_size
                self.pool.notify_chars = set()
                self.pool.active_session = self
                self.client = client
                self.notify_chars = []
                return {
                    "ok": True,
                    "address": address,
                    "connected": bool(client.is_connected),
                    "mtu_size": mtu_size,
                    "services": services_out,
                }

        if cmd == "is_connected":
            return {"ok": True, "connected": bool(self.client is not None and self.client.is_connected)}

        if cmd == "disconnect":
            await self.disconnect(force_ble=bool(msg.get("force", False)))
            return {"ok": True}

        if self.client is None or not self.client.is_connected:
            return {"ok": False, "error": "not_connected"}

        if cmd == "read":
            data = await self.client.read_gatt_char(str(msg["char_uuid"]))
            return {"ok": True, "data_hex": bytes(data).hex()}

        if cmd == "write":
            raw = bytes.fromhex(str(msg["data_hex"]))
            response = bool(msg.get("response", False))
            await self.client.write_gatt_char(str(msg["char_uuid"]), raw, response=response)
            return {"ok": True}

        if cmd == "subscribe":
            char_uuid = str(msg["char_uuid"])
            char_key = char_uuid.lower()
            self.pool.active_session = self
            if char_key not in self.pool.notify_chars:
                loop = asyncio.get_running_loop()

                def _on_notify(_sender: Any, data: bytearray) -> None:
                    target = self.pool.active_session
                    if target is not None:
                        payload = {"event": "notify", "char_uuid": char_uuid, "data_hex": bytes(data).hex()}
                        loop.create_task(target.send(payload))

                await self.client.start_notify(char_uuid, _on_notify)
                self.pool.notify_chars.add(char_key)
            if char_key not in self.notify_chars:
                self.notify_chars.append(char_key)
            return {"ok": True}

        return {"ok": False, "error": f"unknown_cmd: {cmd}"}
