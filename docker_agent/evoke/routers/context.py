from __future__ import annotations

import contextlib
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException

from evoke.services import activity_queries, ingestion
from evoke.db import db
from evoke.schemas.context import DeviceUpdateReq, PlaceRuleReq
from evoke.services.context_service import (
    build_current_context,
    enrich_devices_list,
    format_device_row,
    rebuild_daily_timeline,
    resolve_place_label,
)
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
        return {"ok": True, "devices": enrich_devices_list(conn)}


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
        # Both modes respect invalidation, including late device imports.
        return {"ok": True, **rebuild_daily_timeline(conn, target_date)}


@router.get("/api/context/stats")
async def get_context_stats(days: int = 7) -> Dict[str, Any]:
    return activity_queries.get_context_stats(days)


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
                raw_mac = await ingestion.read_router_mac()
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
