"""Bridge reads and per-source transactions. A failed Apple import cannot discard Mac activity."""
from __future__ import annotations

import datetime
from dataclasses import dataclass

from evoke.bridge_client import BridgeClient
from evoke.db import db
from evoke.services.activity_labels import describe_activity
from evoke.services.activity_storage import record_mac_sample
from evoke.services.band_manager import band_manager
from evoke.services.context_service import (
    classify_mac_app, ingest_apple_shared_data, resolve_place_label,
)
from evoke.services.telemetry_storage import upsert_device_row
from evoke.state import app_state
from evoke.utils import normalize_mac, now_dt


async def refresh_apple() -> dict:
    async with BridgeClient() as client:
        shared = await client.get_apple_shared_status()
    if not shared.get("ok"):
        raise ConnectionError("Apple Reader unavailable")
    if shared.get("fda_granted") and any(
        shared.get(key) for key in ("screen_time_today", "rmadmin_devices", "biome_devices")
    ):
        with db.transaction() as conn:
            ingest_apple_shared_data(conn, shared)
    app_state.cached_apple_shared = shared
    app_state.last_apple_shared_sync_at = now_dt()
    return shared


async def read_router_mac() -> str:
    async with BridgeClient() as client:
        ctx = await client.get_host_context()
    return str((ctx.get("network") or {}).get("router_mac") or "").strip()


@dataclass(frozen=True)
class MacSample:
    app: dict
    changed: bool
    title_changed: bool


async def collect_mac(now: datetime.datetime, cfg: dict) -> MacSample | None:
    if not cfg.get("mac_monitor_enabled", True):
        app_state.current_mac_app = {}
        return None
    async with BridgeClient() as client:
        win = await client.get_host_context()

    return _store_mac(now, cfg, win)


def _store_mac(now: datetime.datetime, cfg: dict, win: dict) -> MacSample | None:
    if not win.get("ok"):
        app_state.current_mac_app = {}
        return None

    now_s = now.strftime("%Y-%m-%d %H:%M:%S")

    app_name = str(win.get("app_name") or "")
    bundle_id = str(win.get("bundle_id") or "")
    tab_title = str(win.get("tab_title") or "")
    tab_url = str(win.get("tab_url") or "")
    idle_sec = float(win.get("idle_sec") or 0.0)
    screen_locked = bool(win.get("screen_locked"))
    power_info = win.get("power") if isinstance(win.get("power"), dict) else {}
    net_info = win.get("network") if isinstance(win.get("network"), dict) else {}
    router_mac = normalize_mac(str(net_info.get("router_mac") or ""))
    hostname = str(win.get("hostname") or "")
    model = str(win.get("model") or "")
    idle_threshold = max(30, int(cfg.get("mac_idle_threshold_sec", 180)))
    is_idle = screen_locked or (idle_sec >= idle_threshold)
    mac_status = "locked" if screen_locked else ("idle" if is_idle else "active")

    host_context = {
        "idle_sec": idle_sec,
        "screen_locked": screen_locked,
        "power": power_info,
        "network": {**net_info, "router_mac": router_mac},
        "hostname": hostname,
        "model": model,
        "updated_at": now_s,
    }

    cat, display_label = classify_mac_app(app_name, bundle_id, cfg, tab_title=tab_title, tab_url=tab_url)
    if cat == "distraction" and app_state.is_temp_whitelisted(display_label):
        cat = "neutral"
    with db.transaction() as conn_a:
        location_label = resolve_place_label(conn_a, router_mac) if router_mac else ""
        upsert_device_row(
            conn_a,
            device_id="mac-local",
            name=hostname or "Mac",
            device_type="desktop",
            platform="macos",
            status=mac_status,
            location_label=location_label,
            router_mac=router_mac,
            battery_percent=power_info.get("battery_percent"),
            last_seen_at=now_s,
            meta={"model": model, "idle_sec": idle_sec, "screen_locked": screen_locked, "interface": net_info.get("interface", "")},
        )
        upsert_device_row(
            conn_a,
            device_id="band-mi9pro",
            name="小米手环 9 Pro",
            device_type="wearable",
            platform="xiaomi_band",
            status="online" if band_manager.connected else "offline",
            location_label=location_label if band_manager.connected else "",
            last_seen_at=now_s if band_manager.connected else (band_manager.last_connected_at or now_s),
        )
        if is_idle:
            record_mac_sample(
                conn_a, now, "screen_lock" if screen_locked else "idle",
                "锁屏" if screen_locked else "电脑空闲", "", "idle", location_label,
                f"idle={round(idle_sec)}s", {"idle_sec": idle_sec, "screen_locked": screen_locked},
            )
        elif display_label:
            record_mac_sample(
                conn_a, now, "app_usage", display_label, bundle_id, cat, location_label,
                (tab_title or tab_url)[:240], {"tab_title": tab_title, "tab_url": tab_url} if tab_url or tab_title else {},
            )

    app_state.current_host_context = host_context
    changed = (
        display_label != app_state.current_mac_app.get("display_label")
        or cat != app_state.current_mac_app.get("category")
        or mac_status != app_state.current_mac_app.get("status")
    )
    previous = app_state.current_mac_app
    if (not is_idle and previous.get("status") == "active" and previous.get("display_label")
            and display_label and previous["display_label"] != display_label):
        app_state.record_window_switch()

    # Window titles are for live display only. Keep them out of activity history.
    title = "" if is_idle else (tab_title or str(win.get("window_title") or ""))
    title_changed = title != app_state.current_mac_app.get("window_title")
    app_state.current_mac_app = {
        "window_title": title,
        "activity_description": describe_activity(display_label),
        "app_name": app_name,
        "bundle_id": bundle_id,
        "tab_title": tab_title,
        "tab_url": tab_url,
        "display_label": display_label,
        "category": cat,
        "status": mac_status,
        "idle_sec": idle_sec,
        "screen_locked": screen_locked,
        "location_label": location_label,
        "updated_at": now_s,
    }

    return MacSample(app_state.current_mac_app, changed, title_changed)
