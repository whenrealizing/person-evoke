from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

_CHROMIUM_BROWSERS = ("Google Chrome", "Arc", "Microsoft Edge", "Brave Browser")

_cg_session_fn: Any = None
_cg_session_checked: bool = False
_hw_model_cache: Optional[str] = None
_net_fp_cache: Tuple[float, Optional[Dict[str, Any]]] = (0.0, None)
_last_reader_kickstart: float = 0.0

_APPLE_SHARED_CACHE_PATH = os.path.expanduser("~/Library/Application Support/PersonEvoke/apple_shared.json")
_APPLE_READER_APP_PATH = os.path.expanduser("~/Library/Application Support/PersonEvoke/PersonEvokeReader.app")


def check_macos_hid_acl_conflict() -> bool:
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


def get_macos_browser_tab(app_name: str) -> Tuple[str, str]:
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


def notify_macos(title: str, message: str, sound: str = "Glass") -> Dict[str, Any]:
    if sys.platform != "darwin":
        return {"ok": False, "error": "unsupported_platform"}

    def _esc(s: str) -> str:
        return str(s or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")[:240]

    script = f'display notification "{_esc(message)}" with title "{_esc(title)}" sound name "{_esc(sound or "Glass")}"'
    try:
        res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=2.0)
        return {"ok": res.returncode == 0, "error": (res.stderr or "").strip() or None}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# NSWorkspace can retain the first foreground app in our long-lived asyncio
# worker without a Cocoa run loop. Query a fresh process on each poll.
_FRONTMOST_SCRIPT = """
ObjC.import("AppKit");
const app = $.NSWorkspace.sharedWorkspace.frontmostApplication;
let title = "";
try {
    ObjC.import("CoreGraphics");
    // On-screen, non-desktop windows in front-to-back order. No screenshot.
    const windows = ObjC.castRefToObject($.CGWindowListCopyWindowInfo(17, 0));
    const front = ObjC.deepUnwrap(windows).find(w =>
        w.kCGWindowOwnerPID === app.processIdentifier && w.kCGWindowLayer === 0);
    if (front) title = front.kCGWindowName || "";
} catch (_) {}
JSON.stringify([ObjC.unwrap(app.localizedName), ObjC.unwrap(app.bundleIdentifier), app.processIdentifier, title]);
"""


def _frontmost_app() -> Tuple[str, str, int, str]:
    result = subprocess.run(
        ["/usr/bin/osascript", "-l", "JavaScript", "-e", _FRONTMOST_SCRIPT],
        capture_output=True, text=True, timeout=1.0, check=True,
    )
    name, bundle, pid, title = json.loads(result.stdout)
    if not isinstance(name, str) or not name or not isinstance(pid, int) or pid <= 0:
        raise ValueError("no_foreground_app")
    return name, str(bundle or ""), pid, str(title or "").strip()[:160]


def get_macos_active_window() -> Dict[str, Any]:
    if sys.platform != "darwin":
        return {"ok": False, "error": "unsupported_platform"}
    try:
        name, bundle, pid, window_title = _frontmost_app()
        tab_title, tab_url = "", ""
        if name in _CHROMIUM_BROWSERS or name == "Safari":
            tab_title, tab_url = get_macos_browser_tab(name)
            # Browser scripting can take long enough for the user to switch.
            current = _frontmost_app()
            if current[2] != pid:
                name, bundle, pid, window_title = current
                tab_title, tab_url = "", ""
        return {
            "ok": True,
            "app_name": name,
            "bundle_id": bundle,
            "pid": pid,
            "window_title": window_title,
            "tab_title": tab_title,
            "tab_url": tab_url,
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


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


def get_macos_idle_sec() -> float:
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


def get_macos_screen_locked() -> bool:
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


def get_macos_power() -> Dict[str, Any]:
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


def get_macos_network_fingerprint() -> Dict[str, Any]:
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


def get_macos_model() -> str:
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


def get_macos_host_context() -> Dict[str, Any]:
    win = get_macos_active_window()
    out: Dict[str, Any] = dict(win)
    out["idle_sec"] = get_macos_idle_sec()
    out["screen_locked"] = get_macos_screen_locked()
    out["power"] = get_macos_power()
    out["network"] = get_macos_network_fingerprint()
    out["hostname"] = socket.gethostname()
    out["model"] = get_macos_model()
    return out


def get_apple_shared_status() -> Dict[str, Any]:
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
