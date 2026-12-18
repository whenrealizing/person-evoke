from __future__ import annotations

import contextlib
import datetime
import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException

from evoke.bridge_client import BridgeClient
from evoke.db import db
from evoke.schemas.context import DeviceUpdateReq, IngestBatchReq, PlaceRuleReq
from evoke.services.context_service import (
    analyze_timeline_segments,
    build_current_context,
    enrich_devices_list,
    format_device_row,
    ingest_apple_shared_data,
    rebuild_daily_timeline,
    resolve_place_label,
)
from evoke.services.health_service import upsert_device_row
from evoke.state import app_state
from evoke.utils import normalize_mac, now_dt, now_str

router = APIRouter()


@router.get("/api/context/now")
async def get_context_now() -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, **build_current_context(conn)}


@router.get("/api/devices")
async def get_devices() -> Dict[str, Any]:
    with db.connect() as conn:
        if app_state.current_host_context.get("updated_at"):
            net = app_state.current_host_context.get("network") or {}
            rmac = normalize_mac(str(net.get("router_mac") or ""))
            loc = resolve_place_label(conn, rmac) if rmac else ""
            pwr = app_state.current_host_context.get("power") or {}
            upsert_device_row(
                conn,
                device_id="mac-local",
                name=str(app_state.current_host_context.get("hostname") or "Mac"),
                device_type="desktop",
                platform="macos",
                status=str(app_state.current_mac_app.get("status") or "active"),
                location_label=loc,
                router_mac=rmac,
                battery_percent=pwr.get("battery_percent"),
                last_seen_at=str(app_state.current_host_context.get("updated_at") or now_str()),
            )
            conn.commit()
        devices = enrich_devices_list(conn)
        return {"ok": True, "devices": devices}


@router.patch("/api/devices/{device_id}")
async def update_device_meta(device_id: str, req: DeviceUpdateReq) -> Dict[str, Any]:
    with db.transaction() as conn:
        existing = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail=f"设备不存在: {device_id}")
        alias = str(existing["alias"] or "") if "alias" in existing.keys() else ""
        custom_type = str(existing["custom_type"] or "") if "custom_type" in existing.keys() else ""
        hidden = int(existing["hidden"] or 0) if "hidden" in existing.keys() else 0

        if req.alias is not None:
            alias = req.alias.strip()[:40]
        if req.custom_type is not None:
            ct = req.custom_type.strip().lower()
            if ct not in ("", "desktop", "phone", "tablet", "wearable"):
                raise HTTPException(status_code=400, detail=f"无效设备类型: {req.custom_type}")
            custom_type = ct
        if req.hidden is not None:
            hidden = 1 if req.hidden else 0

        conn.execute(
            "UPDATE devices SET alias = ?, custom_type = ?, hidden = ? WHERE device_id = ?",
            (alias, custom_type, hidden, device_id),
        )
        conn.commit()
        devices = enrich_devices_list(conn)
        updated = next((d for d in devices if d["device_id"] == device_id), None)
        if updated is None:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            updated = format_device_row(dict(row))
        return {"ok": True, "device": updated}


@router.get("/api/timeline")
async def get_daily_timeline(date: Optional[str] = None, rebuild: bool = True) -> Dict[str, Any]:
    target_date = (date or "").strip() or now_dt().strftime("%Y-%m-%d")
    with db.connect() as conn:
        if rebuild:
            data = rebuild_daily_timeline(conn, target_date)
            return {"ok": True, **data}
        rows = conn.execute(
            "SELECT * FROM activity_segments WHERE date_str = ? ORDER BY started_at ASC",
            (target_date,),
        ).fetchall()
        if not rows:
            data = rebuild_daily_timeline(conn, target_date)
            return {"ok": True, **data}
        raw_segs = []
        for r in rows:
            d = dict(r)
            try:
                d["meta"] = json.loads(d.pop("meta_json", "{}") or "{}")
            except Exception:
                d["meta"] = {}
            raw_segs.append(d)
        data = analyze_timeline_segments(conn, target_date, raw_segs, filtered_short_count=0)
        return {"ok": True, **data}


@router.get("/api/context/stats")
async def get_context_stats(days: int = 7) -> Dict[str, Any]:
    days_clamped = max(1, min(days, 90))
    now_val = now_dt()
    start_dt = (now_val - datetime.timedelta(days=days_clamped - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    start_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as conn:
        rebuild_daily_timeline(conn, now_val.strftime("%Y-%m-%d"))
        state_rows = conn.execute(
            "SELECT state, SUM(duration_sec) AS secs FROM activity_segments WHERE started_at >= ? GROUP BY state",
            (start_str,),
        ).fetchall()
        dev_rows = conn.execute(
            "SELECT primary_device, SUM(duration_sec) AS secs FROM activity_segments WHERE started_at >= ? GROUP BY primary_device",
            (start_str,),
        ).fetchall()
        top_rows = conn.execute(
            """
            SELECT title, state, primary_device, SUM(duration_sec) AS secs
            FROM activity_segments
            WHERE started_at >= ? AND state != 'idle_or_away'
            GROUP BY title, state, primary_device
            ORDER BY secs DESC
            LIMIT 15
            """,
            (start_str,),
        ).fetchall()
        health_rows = conn.execute(
            """
            SELECT substr(created_at, 1, 10) AS day,
                   MAX(steps) AS max_steps,
                   ROUND(AVG(heart_rate_bpm)) AS avg_hr,
                   MAX(calories) AS max_calories
            FROM health_snapshots
            WHERE created_at >= ?
            GROUP BY day
            ORDER BY day DESC
            """,
            (start_str,),
        ).fetchall()
        return {
            "ok": True,
            "days": days_clamped,
            "since": start_str,
            "by_state_minutes": {r["state"]: round(int(r["secs"] or 0) / 60, 1) for r in state_rows},
            "by_device_minutes": {r["primary_device"]: round(int(r["secs"] or 0) / 60, 1) for r in dev_rows},
            "top_activities": [
                {
                    "title": r["title"],
                    "state": r["state"],
                    "device": r["primary_device"],
                    "minutes": round(int(r["secs"] or 0) / 60, 1),
                }
                for r in top_rows
            ],
            "daily_health": [dict(r) for r in health_rows],
        }


@router.get("/api/places")
async def get_places() -> Dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM place_rules ORDER BY id DESC").fetchall()
        net = app_state.current_host_context.get("network") or {}
        cur_mac = normalize_mac(str(net.get("router_mac") or ""))
        return {
            "ok": True,
            "current_router_mac": cur_mac,
            "current_location_label": resolve_place_label(conn, cur_mac) if cur_mac else "",
            "places": [dict(r) for r in rows],
        }


@router.post("/api/places")
async def save_place(req: PlaceRuleReq) -> Dict[str, Any]:
    label = req.label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="地点名称不能为空")
    raw_mac = (req.router_mac or "").strip()
    if not raw_mac:
        net = app_state.current_host_context.get("network") or {}
        raw_mac = str(net.get("router_mac") or "").strip()
        if not raw_mac:
            with contextlib.suppress(Exception):
                async with BridgeClient() as client:
                    ctx = await client.get_host_context()
                raw_mac = str(((ctx.get("network") or {}).get("router_mac")) or "").strip()
    norm_mac = normalize_mac(raw_mac)
    if not norm_mac:
        raise HTTPException(status_code=400, detail="未检测到当前路由器 MAC 地址，请手动传入 router_mac")
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO place_rules (router_mac, label, note, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(router_mac) DO UPDATE SET
                label = excluded.label,
                note = excluded.note
            """,
            (norm_mac, label, req.note.strip(), now_str()),
        )
        conn.execute("UPDATE devices SET location_label = ? WHERE router_mac = ?", (label, norm_mac))
        rows = conn.execute("SELECT * FROM place_rules ORDER BY id DESC").fetchall()
        app_state.current_mac_app["location_label"] = label
        return {"ok": True, "router_mac": norm_mac, "label": label, "places": [dict(r) for r in rows]}


@router.delete("/api/places/{place_id}")
async def delete_place(place_id: int) -> Dict[str, Any]:
    with db.transaction() as conn:
        conn.execute("DELETE FROM place_rules WHERE id = ?", (place_id,))
        rows = conn.execute("SELECT * FROM place_rules ORDER BY id DESC").fetchall()
        return {"ok": True, "places": [dict(r) for r in rows]}


@router.post("/api/ingest/events")
async def ingest_events(req: IngestBatchReq) -> Dict[str, Any]:
    with db.transaction() as conn:
        if req.device and req.device.get("device_id"):
            d = req.device
            upsert_device_row(
                conn,
                device_id=str(d["device_id"]),
                name=str(d.get("name") or d["device_id"]),
                device_type=str(d.get("device_type") or "other"),
                platform=str(d.get("platform") or ""),
                status=str(d.get("status") or "online"),
                location_label=str(d.get("location_label") or ""),
                router_mac=str(d.get("router_mac") or ""),
                battery_percent=d.get("battery_percent"),
                meta=d.get("meta") if isinstance(d.get("meta"), dict) else None,
            )
        inserted = 0
        skipped = 0
        for ev in req.events:
            ended = (ev.ended_at or "").strip() or ev.started_at
            ev_id = (ev.event_id or "").strip() or None
            payload_s = json.dumps(ev.payload or {}, ensure_ascii=False)
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO telemetry_events (
                    event_id, device_id, source, event_type, app_name, bundle_id,
                    detail, category, location_label, started_at, ended_at, duration_sec, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev_id,
                    ev.device_id,
                    ev.source,
                    ev.event_type,
                    ev.app_name,
                    ev.bundle_id,
                    ev.detail,
                    ev.category,
                    ev.location_label,
                    ev.started_at,
                    ended,
                    max(0, int(ev.duration_sec)),
                    payload_s,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
            else:
                skipped += 1
        return {"ok": True, "inserted": inserted, "skipped": skipped, "total": len(req.events)}


@router.get("/api/apple/shared-status")
async def get_apple_shared_status() -> Dict[str, Any]:
    try:
        async with BridgeClient() as client:
            shared = await client.get_apple_shared_status()
        if shared.get("ok"):
            app_state.cached_apple_shared = shared
            app_state.last_apple_shared_sync_at = now_dt()
            if shared.get("fda_granted") and (
                shared.get("screen_time_today") or shared.get("rmadmin_devices") or shared.get("biome_devices")
            ):
                with db.connect() as conn:
                    ingest_apple_shared_data(conn, shared)
    except Exception as exc:
        return {
            "ok": True,
            **app_state.cached_apple_shared,
            "probe_error": str(exc),
            "setup_hint": "如需读取 iPhone 屏幕使用时间与跨设备专注模式，请在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」仅授权专用只读小程序 ~/Library/Application Support/PersonEvoke/PersonEvokeReader.app（Python 无需任何完全磁盘访问权限）。",
        }
    hint = (
        "专用只读小程序 PersonEvokeReader.app 已授权，跨设备屏幕使用时间与专注模式自动同步中（Python 保持零全盘权限）。"
        if app_state.cached_apple_shared.get("fda_granted")
        else "当前 Python 保持零全盘权限。如需打通 iPhone 屏幕使用时间与跨设备专注模式，请在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」仅添加专用只读小程序：~/Library/Application Support/PersonEvoke/PersonEvokeReader.app（记得关闭 python3.9 的权限）。"
    )
    return {"ok": True, **app_state.cached_apple_shared, "setup_hint": hint}
