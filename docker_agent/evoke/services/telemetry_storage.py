"""Shared device and event writes. Callers own the transaction."""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, Literal, Optional

from evoke.schemas.context import IngestEventItem
from evoke.utils import normalize_mac, now_str


def upsert_device_row(
    conn: sqlite3.Connection,
    device_id: str,
    name: str,
    device_type: str,
    platform: str = "",
    status: str = "online",
    location_label: str = "",
    router_mac: str = "",
    battery_percent: Optional[int] = None,
    last_seen_at: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> None:
    seen = now_str() if last_seen_at is None else str(last_seen_at)
    norm_mac = normalize_mac(router_mac)
    meta_str = json.dumps(meta or {}, ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO devices (
            device_id, name, device_type, platform, status,
            location_label, router_mac, battery_percent, last_seen_at, meta_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(device_id) DO UPDATE SET
            name = CASE WHEN excluded.name != '' THEN excluded.name ELSE devices.name END,
            device_type = CASE WHEN excluded.device_type != '' THEN excluded.device_type ELSE devices.device_type END,
            platform = CASE WHEN excluded.platform != '' THEN excluded.platform ELSE devices.platform END,
            status = excluded.status,
            location_label = CASE WHEN excluded.location_label != '' THEN excluded.location_label ELSE devices.location_label END,
            router_mac = CASE WHEN excluded.router_mac != '' THEN excluded.router_mac ELSE devices.router_mac END,
            battery_percent = COALESCE(excluded.battery_percent, devices.battery_percent),
            last_seen_at = CASE
                WHEN excluded.last_seen_at = '' THEN devices.last_seen_at
                WHEN devices.last_seen_at = '' OR excluded.last_seen_at > devices.last_seen_at THEN excluded.last_seen_at
                ELSE devices.last_seen_at
            END,
            meta_json = CASE WHEN excluded.meta_json != '{}' THEN excluded.meta_json ELSE devices.meta_json END
        """,
        (device_id, name, device_type, platform, status, location_label, norm_mac, battery_percent, seen, meta_str),
    )


_INSERT = """
INSERT INTO telemetry_events (
    event_id, device_id, source, event_type, app_name, bundle_id,
    detail, category, location_label, started_at, ended_at, duration_sec, payload_json
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
_CONFLICT = {
    "strict": "",
    "skip": "ON CONFLICT(event_id) DO NOTHING",
    "refresh_usage": """
ON CONFLICT(event_id) DO UPDATE SET
    app_name = excluded.app_name,
    category = excluded.category,
    ended_at = excluded.ended_at,
    duration_sec = excluded.duration_sec,
    payload_json = excluded.payload_json
WHERE telemetry_events.app_name != excluded.app_name
   OR telemetry_events.category != excluded.category
   OR telemetry_events.ended_at != excluded.ended_at
   OR telemetry_events.duration_sec != excluded.duration_sec
   OR telemetry_events.payload_json != excluded.payload_json
""",
}


def write_event(
    conn: sqlite3.Connection, event: IngestEventItem, *,
    conflict: Literal["strict", "skip", "refresh_usage"] = "skip",
) -> bool:
    """Return whether the row changed. Only cumulative usage can revise a previous event."""
    cur = conn.execute(
        _INSERT + _CONFLICT[conflict],
        (
            (event.event_id or "").strip() or None, event.device_id, event.source,
            event.event_type, event.app_name, event.bundle_id, event.detail, event.category,
            event.location_label, event.started_at, (event.ended_at or "").strip() or event.started_at,
            max(0, event.duration_sec),
            json.dumps(event.payload or {}, ensure_ascii=False, sort_keys=True),
        ),
    )
    return cur.rowcount > 0
