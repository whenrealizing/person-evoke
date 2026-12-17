from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from bleak import BleakClient, BleakScanner

BRIDGE_HOST = os.environ.get("BRIDGE_HOST", "127.0.0.1")
BRIDGE_PORT = int(os.environ.get("BRIDGE_PORT", "18923"))
BRIDGE_TOKEN = os.environ.get("BRIDGE_TOKEN", "")
BRIDGE_STREAM_LIMIT = 4 * 1024 * 1024


_macos_delegate: Any = None
_shared_ble_lock = asyncio.Lock()
_shared_ble: Dict[str, Any] = {
    "address": None,
    "client": None,
    "services_out": [],
    "mtu_size": 23,
    "notify_chars": set(),
    "active_session": None,
}


def _get_macos_delegate() -> Any:
    global _macos_delegate
    if sys.platform != "darwin":
        return None
    if _macos_delegate is None:
        from bleak.backends.corebluetooth.CentralManagerDelegate import CentralManagerDelegate

        _macos_delegate = CentralManagerDelegate.alloc().init()
    return _macos_delegate


async def _ensure_macos_delegate(timeout: float = 2.5) -> Any:
    delegate = _get_macos_delegate()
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


def _check_macos_hid_acl_conflict() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        res = subprocess.run(["system_profiler", "SPBluetoothDataType"], capture_output=True, text=True, timeout=3.0)
        if res.returncode != 0 or not res.stdout:
            return False
        lines = res.stdout.splitlines()
        for i, line in enumerate(lines):
            if "Xiaomi Smart Band" in line:
                window = "\n".join(lines[i : min(len(lines), i + 8)])
                if "HID ACL" in window and "HID BLE" not in window:
                    return True
    except Exception:
        pass
    return False


_CHROMIUM_BROWSERS = ("Google Chrome", "Arc", "Microsoft Edge", "Brave Browser")


def _get_macos_browser_tab(app_name: str) -> Tuple[str, str]:
    if sys.platform != "darwin" or not app_name:
        return "", ""
    script = ""
    if app_name in _CHROMIUM_BROWSERS:
        script = (
            f'tell application "{app_name}" to if (count of windows) > 0 then '
            'return (title of active tab of front window) & " ||| " & (URL of active tab of front window)'
        )
    elif app_name == "Safari":
        script = (
            'tell application "Safari" to if (count of windows) > 0 then '
            'return (name of current tab of front window) & " ||| " & (URL of current tab of front window)'
        )
    if not script:
        return "", ""
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=0.8)
        if res.returncode != 0:
            return "", ""
        out = (res.stdout or "").strip()
        if " ||| " in out:
            title, url = out.split(" ||| ", 1)
            return title.strip()[:160], url.strip()[:300]
        return out[:160], ""
    except Exception:
        return "", ""


def _notify_macos(title: str, message: str, sound: str = "Glass") -> Dict[str, Any]:
    if sys.platform != "darwin":
        return {"ok": False, "error": "unsupported_platform"}
    esc = lambda s: str(s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:240]
    script = f'display notification "{esc(message)}" with title "{esc(title)}" sound name "{esc(sound or "Glass")}"'
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=2.0)
        return {"ok": res.returncode == 0, "error": (res.stderr or "").strip() or None}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _get_macos_active_window() -> Dict[str, Any]:
    if sys.platform != "darwin":
        return {"ok": False, "error": "unsupported_platform"}
    try:
        from AppKit import NSWorkspace

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return {"ok": True, "app_name": "", "bundle_id": "", "pid": 0, "tab_title": "", "tab_url": ""}
        name = str(app.localizedName() or "")
        tab_title, tab_url = _get_macos_browser_tab(name)
        return {
            "ok": True,
            "app_name": name,
            "bundle_id": str(app.bundleIdentifier() or ""),
            "pid": int(app.processIdentifier() or 0),
            "tab_title": tab_title,
            "tab_url": tab_url,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


_cg_session_fn: Any = None
_cg_session_checked: bool = False
_hw_model_cache: Optional[str] = None
_net_fp_cache: Tuple[float, Optional[Dict[str, Any]]] = (0.0, None)


def _get_cg_session_dict_fn() -> Any:
    global _cg_session_fn, _cg_session_checked
    if _cg_session_checked:
        return _cg_session_fn
    _cg_session_checked = True
    if sys.platform != "darwin":
        return None
    try:
        import objc
        from Foundation import NSBundle

        bundle = NSBundle.bundleWithPath_("/System/Library/Frameworks/CoreGraphics.framework")
        if bundle is not None:
            ns: Dict[str, Any] = {}
            objc.loadBundleFunctions(bundle, ns, [("CGSessionCopyCurrentDictionary", b"@")])
            _cg_session_fn = ns.get("CGSessionCopyCurrentDictionary")
    except Exception:
        _cg_session_fn = None
    return _cg_session_fn


def _get_macos_idle_sec() -> float:
    if sys.platform != "darwin":
        return 0.0
    try:
        res = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True, timeout=1.5)
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if "HIDIdleTime" in line and "=" in line:
                    raw_val = line.split("=", 1)[1].strip()
                    idle_ns = int(raw_val)
                    return round(max(0.0, idle_ns / 1e9), 1)
    except Exception:
        pass
    return 0.0


def _get_macos_screen_locked() -> bool:
    if sys.platform != "darwin":
        return False
    try:
        fn = _get_cg_session_dict_fn()
        if fn is None:
            return False
        sess = fn()
        if not sess:
            return False
        if bool(sess.get("CGSSessionScreenIsLocked", False)):
            return True
        if sess.get("kCGSSessionOnConsoleKey") is False:
            return True
    except Exception:
        pass
    return False


def _get_macos_power() -> Dict[str, Any]:
    out: Dict[str, Any] = {"power_source": "unknown", "battery_percent": None, "charging": None}
    if sys.platform != "darwin":
        return out
    try:
        res = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=1.5)
        if res.returncode != 0:
            return out
        txt = res.stdout or ""
        if "AC Power" in txt:
            out["power_source"] = "ac"
        elif "Battery Power" in txt:
            out["power_source"] = "battery"
        m_pct = re.search(r"(\d{1,3})%", txt)
        if m_pct:
            out["battery_percent"] = int(m_pct.group(1))
        low = txt.lower()
        if "charging;" in low or "charged;" in low or "finishing charge" in low:
            out["charging"] = "discharging" not in low
        elif "discharging" in low:
            out["charging"] = False
    except Exception:
        pass
    return out


def _normalize_mac_addr(mac: str) -> str:
    parts = [p.strip().lower() for p in mac.split(":")]
    if len(parts) == 6 and all(re.fullmatch(r"[0-9a-f]{1,2}", p) for p in parts):
        return ":".join(p.zfill(2) for p in parts)
    return mac.strip().lower()


def _discover_candidate_interfaces() -> List[Tuple[str, str]]:
    """Return [(device, port_type)] prioritizing Wi-Fi and Ethernet."""
    wifi: List[Tuple[str, str]] = []
    eth: List[Tuple[str, str]] = []
    other: List[Tuple[str, str]] = []
    try:
        res = subprocess.run(
            ["networksetup", "-listallhardwareports"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if res.returncode == 0:
            cur_port = ""
            for line in res.stdout.splitlines():
                s = line.strip()
                if s.startswith("Hardware Port:"):
                    cur_port = s.split(":", 1)[1].strip()
                elif s.startswith("Device:"):
                    dev = s.split(":", 1)[1].strip()
                    if re.fullmatch(r"en\d+", dev):
                        lp = cur_port.lower()
                        if "wi-fi" in lp or "airport" in lp:
                            wifi.append((dev, "WiFi"))
                        elif "ethernet" in lp or "lan" in lp:
                            eth.append((dev, "Ethernet"))
                        else:
                            other.append((dev, cur_port or "Network"))
    except Exception:
        pass
    seen = {d for d, _ in (wifi + eth + other)}
    ordered = wifi + eth + other
    for fb in ("en0", "en1", "en2"):
        if fb not in seen:
            ordered.append((fb, "Network"))
    return ordered


def _get_macos_network_fingerprint() -> Dict[str, Any]:
    global _net_fp_cache
    now_mono = time.monotonic()
    if _net_fp_cache[1] is not None and (now_mono - _net_fp_cache[0]) < 30.0:
        return dict(_net_fp_cache[1])

    empty = {"interface": "", "interface_type": "", "router_ip": "", "router_mac": ""}
    if sys.platform != "darwin":
        return empty

    result = dict(empty)
    for iface, default_type in _discover_candidate_interfaces():
        try:
            res = subprocess.run(
                ["ipconfig", "getsummary", iface],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            if res.returncode != 0 or not res.stdout:
                continue
            router_ip = ""
            iface_type = default_type
            link_active = False
            explicit_active = None
            for line in res.stdout.splitlines():
                s = line.strip()
                if s.startswith("Router :"):
                    router_ip = s.split(":", 1)[1].strip()
                elif s.startswith("InterfaceType :"):
                    iface_type = s.split(":", 1)[1].strip() or iface_type
                elif s.startswith("LinkStatusActive :"):
                    link_active = s.split(":", 1)[1].strip().upper() == "TRUE"
                elif s.startswith("Active :"):
                    explicit_active = s.split(":", 1)[1].strip().upper() == "TRUE"
            if not router_ip:
                continue
            if explicit_active is False and not link_active:
                continue
            router_mac = ""
            arp_res = subprocess.run(["arp", "-n", router_ip], capture_output=True, text=True, timeout=1.5)
            if arp_res.returncode == 0 and arp_res.stdout:
                m = re.search(r"([0-9a-fA-F]{1,2}(?::[0-9a-fA-F]{1,2}){5})", arp_res.stdout)
                if m:
                    router_mac = _normalize_mac_addr(m.group(1))
            result = {
                "interface": iface,
                "interface_type": iface_type,
                "router_ip": router_ip,
                "router_mac": router_mac,
            }
            break
        except Exception:
            continue

    _net_fp_cache = (now_mono, dict(result))
    return result


def _get_macos_model() -> str:
    global _hw_model_cache
    if _hw_model_cache is not None:
        return _hw_model_cache
    model = ""
    if sys.platform == "darwin":
        try:
            res = subprocess.run(["sysctl", "-n", "hw.model"], capture_output=True, text=True, timeout=1.0)
            if res.returncode == 0:
                model = (res.stdout or "").strip()
        except Exception:
            pass
    _hw_model_cache = model
    return model


def _get_macos_host_context() -> Dict[str, Any]:
    win = _get_macos_active_window()
    out: Dict[str, Any] = dict(win)
    out["idle_sec"] = _get_macos_idle_sec()
    out["screen_locked"] = _get_macos_screen_locked()
    out["power"] = _get_macos_power()
    out["network"] = _get_macos_network_fingerprint()
    out["hostname"] = socket.gethostname()
    out["model"] = _get_macos_model()
    return out


_last_reader_kickstart: float = 0.0
_APPLE_SHARED_CACHE_PATH = os.path.expanduser("~/Library/Application Support/PersonEvoke/apple_shared.json")
_APPLE_READER_APP_PATH = os.path.expanduser("~/Library/Application Support/PersonEvoke/PersonEvokeReader.app")


def _get_apple_shared_status() -> Dict[str, Any]:
    """Read pre-parsed Apple shared context written by dedicated PersonEvokeReader.app (Python itself holds ZERO FDA)."""
    global _last_reader_kickstart
    now_mono = time.monotonic()
    stale_or_missing = not os.path.exists(_APPLE_SHARED_CACHE_PATH)
    if not stale_or_missing:
        try:
            stale_or_missing = (time.time() - os.path.getmtime(_APPLE_SHARED_CACHE_PATH)) > 120
        except Exception:
            stale_or_missing = True

    if stale_or_missing and (now_mono - _last_reader_kickstart) >= 30.0:
        _last_reader_kickstart = now_mono
        try:
            uid = os.getuid()
            subprocess.run(
                ["launchctl", "kickstart", f"gui/{uid}/com.personevoke.reader"],
                capture_output=True,
                text=True,
                timeout=1.5,
            )
            for _ in range(10):
                if os.path.exists(_APPLE_SHARED_CACHE_PATH):
                    break
                time.sleep(0.1)
        except Exception:
            pass

    if os.path.exists(_APPLE_SHARED_CACHE_PATH):
        try:
            with open(_APPLE_SHARED_CACHE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                data.setdefault("ok", True)
                data.setdefault("reader", "PersonEvokeReader.app")
                data["reader_app_path"] = _APPLE_READER_APP_PATH
                return data
        except Exception:
            pass

    return {
        "ok": True,
        "reader": "PersonEvokeReader.app",
        "reader_app_path": _APPLE_READER_APP_PATH,
        "fda_granted": False,
        "readable": {"dnd_db": False, "biome": False},
        "focus_mode": None,
        "biome_devices": [],
        "screen_time_today": [],
    }


def _is_xiaomi_device(name: Optional[str], service_uuids: List[str], service_data: Dict[str, str]) -> bool:
    lname = (name or "").lower()
    if any(k in lname for k in ("xiaomi", "band", "mi smart", "mi band", "redmi")):
        return True
    for uuid in list(service_uuids) + list(service_data.keys()):
        if "fe95" in uuid.lower():
            return True
    return False


_XIAOMI_GATT_UUIDS = ("FE95", "3802", "180F", "180A", "180D", "1812")


def _retrieve_macos_connected_device(address: str, delegate: Any = None) -> Any:
    """Return a BLEDevice if the target UUID is already connected to macOS."""
    if sys.platform != "darwin":
        return None
    try:
        from CoreBluetooth import CBUUID
        from bleak.backends.device import BLEDevice

        delegate = delegate or _get_macos_delegate()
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


def _retrieve_macos_device(address: str, delegate: Any = None) -> Any:
    """Retrieve a known CoreBluetooth peripheral on macOS by UUID without scanning."""
    if sys.platform != "darwin":
        return None
    try:
        from Foundation import NSUUID
        from bleak.backends.device import BLEDevice

        nsuuid = NSUUID.alloc().initWithUUIDString_(address)
        if nsuuid is None:
            return None
        delegate = delegate or _get_macos_delegate()
        if delegate is None:
            return None
        peripherals = delegate.central_manager.retrievePeripheralsWithIdentifiers_([nsuuid])
        if not peripherals:
            return None
        p = peripherals[0]
        return BLEDevice(p.identifier().UUIDString(), p.name() or "", (p, delegate), -127)
    except Exception:
        return None


def _retrieve_macos_connected_xiaomi(delegate: Any = None) -> List[Dict[str, Any]]:
    """List Xiaomi BLE peripherals already connected to macOS at the system level."""
    if sys.platform != "darwin":
        return []
    try:
        from CoreBluetooth import CBUUID

        delegate = delegate or _get_macos_delegate()
        if delegate is None:
            return []
        cbuuids = [CBUUID.UUIDWithString_(u) for u in _XIAOMI_GATT_UUIDS]
        peripherals = delegate.central_manager.retrieveConnectedPeripheralsWithServices_(cbuuids)
        devices: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for p in peripherals or []:
            addr = p.identifier().UUIDString()
            key = addr.upper()
            if key in seen:
                continue
            seen.add(key)
            name = p.name() or ""
            if not _is_xiaomi_device(name, [], {}):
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


class BleSession:
    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        self.client: Optional[BleakClient] = None
        self.notify_chars: List[str] = []
        self._write_lock = asyncio.Lock()

    async def send(self, payload: Dict[str, Any]) -> None:
        line = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        async with self._write_lock:
            self.writer.write(line)
            await self.writer.drain()

    async def disconnect(self, force_ble: bool = False) -> None:
        if _shared_ble.get("active_session") is self:
            _shared_ble["active_session"] = None
        self.notify_chars.clear()
        self.client = None
        if not force_ble:
            return
        async with _shared_ble_lock:
            shared_client = _shared_ble.get("client")
            if shared_client is not None:
                for char_uuid in list(_shared_ble.get("notify_chars") or []):
                    try:
                        await shared_client.stop_notify(char_uuid)
                    except Exception:
                        pass
                try:
                    if shared_client.is_connected:
                        await shared_client.disconnect()
                except Exception:
                    pass
            _shared_ble.update(
                {
                    "address": None,
                    "client": None,
                    "services_out": [],
                    "mtu_size": 23,
                    "notify_chars": set(),
                    "active_session": None,
                }
            )

    async def handle_command(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        cmd = msg.get("cmd")
        if cmd == "ping":
            return {"ok": True, "pong": True}

        if cmd == "active_window":
            return await asyncio.to_thread(_get_macos_active_window)

        if cmd == "host_context":
            return await asyncio.to_thread(_get_macos_host_context)

        if cmd == "apple_shared_status":
            return await asyncio.to_thread(_get_apple_shared_status)

        if cmd == "notify_mac":
            return await asyncio.to_thread(
                _notify_macos,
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
                is_xiaomi = _is_xiaomi_device(name, service_uuids, service_data)
                devices.append(
                    {
                        "address": dev.address,
                        "name": name or "",
                        "rssi": adv.rssi if adv.rssi is not None else -127,
                        "is_xiaomi": is_xiaomi,
                        "service_uuids": service_uuids,
                        "service_data": service_data,
                        "manufacturer_data": mfg_data,
                    }
                )
            seen_addrs = {d["address"].upper() for d in devices}
            delegate = await _ensure_macos_delegate()
            for dev_info in _retrieve_macos_connected_xiaomi(delegate):
                if dev_info["address"].upper() not in seen_addrs:
                    devices.append(dev_info)
                    seen_addrs.add(dev_info["address"].upper())
            devices.sort(key=lambda d: (d["is_xiaomi"], d["rssi"]), reverse=True)
            return {"ok": True, "devices": devices}

        if cmd == "connect":
            address = str(msg["address"])
            timeout = float(msg.get("timeout", 15.0))
            async with _shared_ble_lock:
                shared_client = _shared_ble.get("client")
                shared_addr = _shared_ble.get("address") or ""
                if (
                    shared_client is not None
                    and shared_client.is_connected
                    and shared_addr.upper() == address.upper()
                ):
                    _shared_ble["active_session"] = self
                    self.client = shared_client
                    self.notify_chars = list(_shared_ble.get("notify_chars") or [])
                    return {
                        "ok": True,
                        "address": address,
                        "connected": True,
                        "mtu_size": int(_shared_ble.get("mtu_size") or 23),
                        "services": list(_shared_ble.get("services_out") or []),
                        "reused": True,
                    }

                if shared_client is not None:
                    for char_uuid in list(_shared_ble.get("notify_chars") or []):
                        try:
                            await shared_client.stop_notify(char_uuid)
                        except Exception:
                            pass
                    try:
                        if shared_client.is_connected:
                            await shared_client.disconnect()
                    except Exception:
                        pass
                    _shared_ble.update(
                        {
                            "address": None,
                            "client": None,
                            "services_out": [],
                            "mtu_size": 23,
                            "notify_chars": set(),
                            "active_session": None,
                        }
                    )

                device = None
                if sys.platform == "darwin":
                    delegate = await _ensure_macos_delegate()
                    device = _retrieve_macos_connected_device(address, delegate)
                    if device is None:
                        device = await BleakScanner.find_device_by_address(address, timeout=min(timeout, 4.0))
                    if device is None:
                        device = _retrieve_macos_device(address, delegate)
                if device is not None:
                    client = BleakClient(device, timeout=timeout)
                else:
                    client = BleakClient(address, timeout=timeout)
                try:
                    await client.connect()
                except asyncio.TimeoutError as exc:
                    if await asyncio.to_thread(_check_macos_hid_acl_conflict):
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
                _shared_ble.update(
                    {
                        "address": address,
                        "client": client,
                        "services_out": services_out,
                        "mtu_size": mtu_size,
                        "notify_chars": set(),
                        "active_session": self,
                    }
                )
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
            _shared_ble["active_session"] = self
            notify_set = _shared_ble.get("notify_chars")
            if not isinstance(notify_set, set):
                notify_set = set()
                _shared_ble["notify_chars"] = notify_set
            if char_key not in notify_set:
                loop = asyncio.get_running_loop()

                def _on_notify(_sender: Any, data: bytearray) -> None:
                    target = _shared_ble.get("active_session")
                    if target is not None:
                        payload = {"event": "notify", "char_uuid": char_uuid, "data_hex": bytes(data).hex()}
                        loop.create_task(target.send(payload))

                await self.client.start_notify(char_uuid, _on_notify)
                notify_set.add(char_key)
            if char_key not in self.notify_chars:
                self.notify_chars.append(char_key)
            return {"ok": True}

        return {"ok": False, "error": f"unknown_cmd: {cmd}"}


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
