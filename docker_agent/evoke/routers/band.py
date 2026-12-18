from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException

from evoke.bridge_client import BridgeClient
from evoke.config import BandConfigError, get_settings
from evoke.db import db
from evoke.miwear import MiBandV2Session, parse_rpk_metadata
from evoke.routers._common import run_band_op
from evoke.schemas.band import (
    AlarmReq,
    DndReq,
    MusicHudReq,
    NotifyReq,
    NotifSettingsReq,
    ReminderReq,
    RpkInstallReq,
    RpkSendReq,
    ScreenOnReq,
    SedentaryReq,
    VibrateReq,
    WeatherSyncReq,
)
from evoke.schemas.schedule import BatchTextReq
from evoke.services.band_manager import alert_band, band_manager
from evoke.services.health_service import save_health_snapshot
from evoke.services.schedule_service import parse_batch_text
from evoke.services.study_service import build_rpk_state_payload, sync_rpk_state_bg
from evoke.services.weather_service import auto_locate_weather, sync_weather_to_band
from evoke.state import app_state, event_bus
from evoke.utils import normalize_mode, parse_date_str, parse_hhmm

router = APIRouter()


@router.post("/api/band/connect")
async def band_connect() -> Dict[str, Any]:
    try:
        res = await band_manager.reconnect()
        db.log_action("web", "band_connect", "ok", "persistent session ready")
        return res
    except BandConfigError as exc:
        db.log_action("web", "band_connect", "error", str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        db.log_action("web", "band_connect", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/band/disconnect")
async def band_disconnect() -> Dict[str, Any]:
    res = await band_manager.disconnect()
    db.log_action("web", "band_disconnect", "ok", "released by user")
    return res


@router.get("/api/band/scan")
async def band_scan(timeout: float = 8.0) -> Dict[str, Any]:
    try:
        async with BridgeClient() as client:
            devices = await client.scan(timeout=timeout)
        return {"ok": True, "devices": devices}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/api/band/status")
async def band_status() -> Dict[str, Any]:
    async def _do(band: MiBandV2Session) -> tuple[Dict[str, Any], Dict[str, Any]]:
        return await band.get_battery(), await band.get_device_info()

    bat, info = await run_band_op("band_status", _do)
    db.log_action("web", "band_status", "ok", f"battery={bat.get('level_percent')}%")
    return {"ok": True, "battery": bat, "info": info}


@router.get("/api/band/stats")
async def band_stats(wait: float = 18.0) -> Dict[str, Any]:
    async def _do(band: MiBandV2Session) -> tuple[Dict[str, Any], Dict[str, Any]]:
        return await band.get_battery(), await band.get_realtime_stats(wait_sec=wait)

    bat, stats = await run_band_op("band_stats", _do)
    with db.connect() as conn:
        save_health_snapshot(conn, bat, stats)
    db.log_action("web", "band_stats", "ok", json.dumps(stats, ensure_ascii=False))
    return {"ok": True, "stats": stats, "battery": bat}


@router.get("/api/band/cached-state")
async def band_cached_state() -> Dict[str, Any]:
    return {"ok": True, "cached": app_state.cached_sync_state is not None, "state": app_state.cached_sync_state}


@router.get("/api/band/events")
async def list_band_events() -> Dict[str, Any]:
    return {"ok": True, "events": list(app_state.recent_band_events)}


@router.get("/api/band/sync-all")
async def band_sync_all(wait: float = 18.0) -> Dict[str, Any]:
    state = await run_band_op("sync_all", lambda band: band.sync_all_state(stats_wait_sec=wait))
    with db.connect() as conn:
        snap = save_health_snapshot(conn, state.get("battery"), state.get("stats"))
    result = {"ok": True, **state, "snapshot": snap}
    app_state.cached_sync_state = result
    if isinstance(state.get("alarms"), dict):
        app_state.cached_band_alarms = list(state["alarms"].get("alarms") or [])
    if isinstance(state.get("reminders"), dict):
        app_state.cached_band_reminders = list(state["reminders"].get("reminders") or [])
    db.log_action(
        "web",
        "sync_all",
        "ok",
        f"{state.get('elapsed_ms')}ms bat={(state.get('battery') or {}).get('level_percent')}% alarms={len((state.get('alarms') or {}).get('alarms', []))} reminders={len((state.get('reminders') or {}).get('reminders', []))}",
    )
    asyncio.create_task(sync_rpk_state_bg())
    return result


@router.get("/api/band/dnd")
async def get_band_dnd() -> Dict[str, Any]:
    res = await run_band_op("get_dnd", lambda band: band.get_dnd(), source=None)
    return {"ok": True, **res}


@router.put("/api/band/dnd")
async def set_band_dnd(req: DndReq) -> Dict[str, Any]:
    res = await run_band_op("dnd", lambda band: band.set_dnd(req.enabled))
    db.log_action("web", "dnd", "ok", f"enabled={req.enabled}")
    return res


@router.post("/api/band/music-hud")
async def push_band_music_hud(req: MusicHudReq) -> Dict[str, Any]:
    res = await run_band_op(
        "music_hud",
        lambda band: band.set_music_info(state=req.state, track=req.track, artist=req.artist, volume=req.volume),
    )
    if req.notify_screen:
        try:
            await alert_band(
                title=f"🎵 {req.track}",
                message=req.artist or "音乐屏状态已更新（打开手环「音乐」应用即可控键）",
                level="gentle",
                source="web",
            )
        except Exception as exc:
            db.log_action("web", "music_hud", "error", str(exc))
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    db.log_action("web", "music_hud", "ok", f"{req.track} | {req.artist} ack={res.get('ack_received')}")
    return res


@router.get("/api/band/weather")
async def get_band_weather() -> Dict[str, Any]:
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
    return {
        "ok": True,
        "cached": app_state.cached_weather is not None,
        "weather": app_state.cached_weather,
        "city": cfg.get("weather_city", "Beijing"),
        "auto_sync": bool(cfg.get("weather_auto_sync", True)),
    }


@router.post("/api/band/weather/sync")
async def sync_band_weather(req: Optional[WeatherSyncReq] = None) -> Dict[str, Any]:
    try:
        r = req or WeatherSyncReq()
        return await sync_weather_to_band(city=r.city, lat=r.lat, lon=r.lon, source="web")
    except Exception as exc:
        db.log_action("web", "sync_weather", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/band/weather/auto-locate")
async def auto_locate_band_weather() -> Dict[str, Any]:
    try:
        return await auto_locate_weather()
    except Exception as exc:
        db.log_action("web", "auto_locate_weather", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/api/band/rpks")
async def list_band_rpks() -> Dict[str, Any]:
    rpk_path = get_settings().rpk_default_path
    local_meta = None
    if rpk_path.exists():
        with contextlib.suppress(Exception):
            raw = rpk_path.read_bytes()
            m = parse_rpk_metadata(raw)
            m.pop("md5", None)
            local_meta = {"path": str(rpk_path), **m}
    band_apps: List[Dict[str, Any]] = []
    band_err: Optional[str] = None
    try:
        res = await band_manager.run(lambda band: band.get_rpks())
        band_apps = res.get("apps", [])
    except Exception as exc:
        band_err = str(exc)
    return {"ok": True, "apps": band_apps, "band_error": band_err, "local_rpk": local_meta}


@router.post("/api/band/rpk/install")
async def install_band_rpk(req: Optional[RpkInstallReq] = None) -> Dict[str, Any]:
    rpk_path = get_settings().rpk_default_path
    if req and req.base64_rpk:
        try:
            rpk_bytes = base64.b64decode(req.base64_rpk)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Base64 解码失败: {exc}") from exc
    else:
        if not rpk_path.exists():
            raise HTTPException(status_code=404, detail=f"未找到本地编译的 RPK 文件: {rpk_path}")
        rpk_bytes = rpk_path.read_bytes()

    def _on_prog(part: int, total: int, pct: int) -> None:
        if part == 1 or part == total or part % 3 == 0:
            event_bus.broadcast("rpk_progress", {"part": part, "total": total, "percent": pct})

    res = await run_band_op("rpk_install", lambda band: band.install_rpk(rpk_bytes, progress_cb=_on_prog))
    db.log_action("web", "rpk_install", "ok", f"{res['meta']['id']} ({res['total_parts']} parts)")
    return res


@router.delete("/api/band/rpk/{app_id}")
async def delete_band_rpk(app_id: str) -> Dict[str, Any]:
    res = await run_band_op("rpk_delete", lambda band: band.delete_rpk(app_id))
    db.log_action("web", "rpk_delete", "ok", app_id)
    return res


@router.post("/api/band/rpk/send")
async def send_band_rpk_msg(req: Optional[RpkSendReq] = None) -> Dict[str, Any]:
    r = req or RpkSendReq()
    if r.payload is not None:
        payload_obj = r.payload
    elif r.sync_state:
        with db.connect() as conn:
            payload_obj = build_rpk_state_payload(conn)
    else:
        raise HTTPException(status_code=400, detail="需要提供 payload 或开启 sync_state")

    raw = json.dumps(payload_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    res = await run_band_op(
        "rpk_send",
        lambda band: band.send_rpk_message(r.app_id, raw, launch=r.launch, sync_connected=r.sync_connected),
    )
    db.log_action("web", "rpk_send", "ok", f"{r.app_id} {len(raw)}B")
    return {**res, "payload": payload_obj}


@router.get("/api/band/screen-on")
async def get_band_screen_on() -> Dict[str, Any]:
    res = await run_band_op("screen_on_notif", lambda band: band.get_screen_on_notifications(), source=None)
    return {"ok": True, **res}


@router.get("/api/band/probe-settings")
async def probe_band_settings() -> Dict[str, Any]:
    return await run_band_op("probe_settings", lambda band: band.probe_readable_settings(), source=None)


@router.put("/api/band/screen-on")
async def set_band_screen_on(req: ScreenOnReq) -> Dict[str, Any]:
    res = await run_band_op("screen_on_notif", lambda band: band.set_screen_on_notifications(req.enabled))
    db.log_action("web", "screen_on_notif", "ok", f"enabled={req.enabled}")
    return res


@router.get("/api/band/notif-settings")
async def get_band_notif_settings() -> Dict[str, Any]:
    res = await run_band_op("notif_settings", lambda band: band.get_misc_notification_settings(), source=None)
    return {"ok": True, **res}


@router.put("/api/band/notif-settings")
async def set_band_notif_settings(req: NotifSettingsReq) -> Dict[str, Any]:
    res = await run_band_op(
        "notif_settings",
        lambda band: band.set_misc_notification_settings(
            wake_screen=req.wake_screen,
            only_when_worn=req.only_when_worn,
            only_when_phone_locked=req.only_when_phone_locked,
        ),
    )
    db.log_action(
        "web",
        "notif_settings",
        "ok",
        f"wake={req.wake_screen} only_when_worn={req.only_when_worn} only_locked={req.only_when_phone_locked}",
    )
    return res


@router.post("/api/band/vibrate")
async def band_vibrate(req: VibrateReq) -> Dict[str, Any]:
    res = await run_band_op("vibrate", lambda band: band.vibrate_pulse(req.duration_sec))
    db.log_action("web", "vibrate", "ok", f"{req.duration_sec}s")
    return res


@router.post("/api/band/notify")
async def band_notify(req: NotifyReq) -> Dict[str, Any]:
    res = await run_band_op(
        "notify",
        lambda band: band.send_alert(req.title, req.message, level=req.level, app_name=req.app_name),
    )
    db.log_action(
        "web",
        "notify",
        "ok",
        f"[{req.level}] ack={res.get('ack_received')} {req.title}: {req.message}",
    )
    return res


@router.get("/api/band/alarms")
async def get_band_alarms() -> Dict[str, Any]:
    res = await run_band_op("get_alarms", lambda band: band.get_alarms())
    app_state.cached_band_alarms = list(res.get("alarms") or [])
    db.log_action("web", "get_alarms", "ok", f"count={len(app_state.cached_band_alarms)}")
    return {"ok": True, **res}


@router.post("/api/band/alarms")
async def add_band_alarm(req: AlarmReq) -> Dict[str, Any]:
    try:
        h, m, _ = parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = normalize_mode(req.mode)
    if mode == "weekend":
        mode = "custom"
        week_days = 96
    else:
        week_days = req.week_days
    res = await run_band_op("add_alarm", lambda band: band.add_alarm(h, m, req.label, mode, week_days, req.enabled))
    db.log_action("web", "add_alarm", "ok", f"{h:02d}:{m:02d} {req.label}")
    return res


@router.put("/api/band/alarms/{alarm_id}")
async def update_band_alarm(alarm_id: int, req: AlarmReq) -> Dict[str, Any]:
    try:
        h, m, _ = parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = normalize_mode(req.mode)
    week_days = 96 if mode == "weekend" else req.week_days
    if mode == "weekend":
        mode = "custom"
    res = await run_band_op(
        "update_alarm",
        lambda band: band.update_alarm(alarm_id, h, m, req.label, mode, week_days, req.enabled),
    )
    db.log_action("web", "update_alarm", "ok", f"id={alarm_id} enabled={req.enabled}")
    return res


@router.delete("/api/band/alarms/{alarm_id}")
async def delete_band_alarm(alarm_id: int) -> Dict[str, Any]:
    res = await run_band_op("delete_alarm", lambda band: band.remove_alarm(alarm_id))
    db.log_action("web", "delete_alarm", "ok", f"id={alarm_id}")
    return res


@router.get("/api/band/reminders")
async def get_band_reminders() -> Dict[str, Any]:
    res = await run_band_op("get_reminders", lambda band: band.get_reminders())
    app_state.cached_band_reminders = list(res.get("reminders") or [])
    db.log_action("web", "get_reminders", "ok", f"count={len(app_state.cached_band_reminders)}")
    return {"ok": True, **res}


@router.post("/api/band/reminders")
async def add_band_reminder(req: ReminderReq) -> Dict[str, Any]:
    try:
        date_str = parse_date_str(req.date)
        _, _, time_str = parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = normalize_mode(req.mode, default="once")
    res = await run_band_op(
        "add_reminder",
        lambda band: band.add_reminder(date_str, time_str, req.title.strip() or "日程提醒", mode, req.repeat_flags),
    )
    db.log_action("web", "add_reminder", "ok", f"{date_str} {time_str} {req.title}")
    return res


@router.put("/api/band/reminders/{reminder_id}")
async def update_band_reminder(reminder_id: int, req: ReminderReq) -> Dict[str, Any]:
    try:
        date_str = parse_date_str(req.date)
        _, _, time_str = parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = normalize_mode(req.mode, default="once")
    res = await run_band_op(
        "update_reminder",
        lambda band: band.update_reminder(
            reminder_id, date_str, time_str, req.title.strip() or "日程提醒", mode, req.repeat_flags
        ),
    )
    db.log_action("web", "update_reminder", "ok", f"id={reminder_id} {date_str} {time_str}")
    return res


@router.delete("/api/band/reminders/{reminder_id}")
async def delete_band_reminder(reminder_id: int) -> Dict[str, Any]:
    res = await run_band_op("delete_reminder", lambda band: band.remove_reminder(reminder_id))
    db.log_action("web", "delete_reminder", "ok", f"id={reminder_id}")
    return res


@router.post("/api/band/alarms/import")
async def import_band_alarms(req: BatchTextReq) -> Dict[str, Any]:
    try:
        items = parse_batch_text(req.content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not items:
        raise HTTPException(status_code=400, detail="没有可导入的闹钟条目")

    async def _do(band: MiBandV2Session) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        if req.replace_existing:
            existing = await band.get_alarms()
            for al in existing.get("alarms", []):
                await band.remove_alarm(al["id"])
                await asyncio.sleep(0.12)
        for it in items:
            mode = it["mode"]
            week_days = 0
            if mode == "weekend":
                mode = "custom"
                week_days = 96
            try:
                r = await band.add_alarm(it["hour"], it["minute"], it["label"], mode, week_days, it["enabled"])
                results.append({"time": it["time"], "label": it["label"], "ok": True, "res": r})
            except Exception as exc:
                results.append({"time": it["time"], "label": it["label"], "ok": False, "error": str(exc)})
            await asyncio.sleep(0.15)
        return results

    results = await run_band_op("import_alarms", _do)
    ok_count = sum(1 for r in results if r["ok"])
    db.log_action("web", "import_alarms", "ok", f"{ok_count}/{len(results)} imported")
    return {"ok": True, "imported": ok_count, "total": len(results), "results": results}


@router.get("/api/band/sedentary")
async def get_sedentary() -> Dict[str, Any]:
    res = await run_band_op("get_sedentary", lambda band: band.get_sedentary())
    db.log_action("web", "get_sedentary", "ok", json.dumps(res, ensure_ascii=False))
    return {"ok": True, "sedentary": res}


@router.put("/api/band/sedentary")
async def set_sedentary(req: SedentaryReq) -> Dict[str, Any]:
    try:
        sh, sm, _ = parse_hhmm(req.start_time)
        eh, em, _ = parse_hhmm(req.end_time)
        lsh, lsm, _ = parse_hhmm(req.lunch_start)
        leh, lem, _ = parse_hhmm(req.lunch_end)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    res = await run_band_op(
        "set_sedentary",
        lambda band: band.set_sedentary(
            on=req.on,
            start_hour=sh,
            start_minute=sm,
            end_hour=eh,
            end_minute=em,
            no_disturb_lunch=req.no_disturb_lunch,
            lunch_start_hour=lsh,
            lunch_start_minute=lsm,
            lunch_end_hour=leh,
            lunch_end_minute=lem,
            stretch_guide=req.stretch_guide,
        ),
    )
    db.log_action("web", "set_sedentary", "ok", json.dumps(res, ensure_ascii=False))
    return res
