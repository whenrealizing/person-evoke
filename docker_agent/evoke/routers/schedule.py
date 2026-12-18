from __future__ import annotations

import asyncio
import contextlib
import datetime
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, HTTPException

from evoke.config import require_band_creds
from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.routers._common import run_band_op
from evoke.schemas.schedule import (
    BatchTextReq,
    CalendarEventReq,
    IcsImportReq,
    RoutineReq,
    UnifiedBatchReq,
    UnifiedScheduleReq,
)
from evoke.services.band_manager import band_manager
from evoke.services.schedule_service import (
    build_unified_band_calendar_payload,
    fire_routine,
    format_event_schedule_item,
    format_routine_schedule_item,
    parse_batch_text,
    parse_ics_events,
    routine_matches_day,
    sync_item_hardware_alarm,
    to_band_alarm_mode,
)
from evoke.state import app_state
from evoke.utils import (
    normalize_dt_str,
    normalize_mode,
    now_dt,
    now_str,
    parse_date_str,
    parse_dt,
    parse_hhmm,
)

router = APIRouter()


@router.post("/api/parse-batch")
async def api_parse_batch(req: BatchTextReq) -> Dict[str, Any]:
    try:
        items = parse_batch_text(req.content)
        return {"ok": True, "count": len(items), "items": items}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/calendar")
async def list_calendar_events() -> Dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM calendar_events ORDER BY start_time ASC, id ASC").fetchall()
        return {"ok": True, "events": [dict(r) for r in rows]}


@router.post("/api/calendar")
async def create_calendar_event(req: CalendarEventReq) -> Dict[str, Any]:
    try:
        start_s = normalize_dt_str(req.start_time)
        end_s = normalize_dt_str(req.end_time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    with db.transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO calendar_events (
                title, description, location, start_time, end_time, all_day, notify_minutes_before, enabled, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                req.title.strip() or "日程",
                req.description.strip(),
                req.location.strip(),
                start_s,
                end_s,
                int(req.all_day),
                max(0, int(req.notify_minutes_before)),
                int(req.enabled),
                now_str(),
            ),
        )
        row = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {"ok": True, "event": dict(row)}


@router.put("/api/calendar/{event_id}")
async def update_calendar_event(event_id: int, req: CalendarEventReq) -> Dict[str, Any]:
    try:
        start_s = normalize_dt_str(req.start_time)
        end_s = normalize_dt_str(req.end_time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    with db.transaction() as conn:
        conn.execute(
            """
            UPDATE calendar_events
            SET title = ?, description = ?, location = ?, start_time = ?, end_time = ?,
                all_day = ?, notify_minutes_before = ?, enabled = ?
            WHERE id = ?
            """,
            (
                req.title.strip() or "日程",
                req.description.strip(),
                req.location.strip(),
                start_s,
                end_s,
                int(req.all_day),
                max(0, int(req.notify_minutes_before)),
                int(req.enabled),
                event_id,
            ),
        )
        row = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="日历事件不存在")
        return {"ok": True, "event": dict(row)}


@router.delete("/api/calendar/{event_id}")
async def delete_calendar_event(event_id: int) -> Dict[str, Any]:
    with db.transaction() as conn:
        conn.execute("DELETE FROM calendar_events WHERE id = ?", (event_id,))
    return {"ok": True, "deleted_id": event_id}


@router.post("/api/band/calendar/sync")
async def sync_band_calendar() -> Dict[str, Any]:
    require_band_creds()
    with db.connect() as conn:
        payload = build_unified_band_calendar_payload(conn, expand_days=3)
    res = await run_band_op("sync_calendar", lambda band: band.sync_calendar(payload, disabled=False))
    db.log_action("web", "sync_calendar", "ok", f"count={res.get('synced_count')} ack={res.get('ack_received')}")
    return res


@router.post("/api/calendar/import-ics")
async def import_ics_calendar(req: IcsImportReq) -> Dict[str, Any]:
    try:
        events = parse_ics_events(req.content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f".ics 解析失败: {exc}") from exc
    if not events:
        raise HTTPException(status_code=400, detail="未在 .ics 中找到有效 VEVENT 日程")
    now = now_str()
    with db.transaction() as conn:
        for ev in events[:50]:
            conn.execute(
                """
                INSERT INTO calendar_events (
                    title, description, location, start_time, end_time, all_day, notify_minutes_before, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    ev["title"],
                    ev["description"],
                    ev["location"],
                    ev["start_time"],
                    ev["end_time"],
                    int(ev["all_day"]),
                    int(ev["notify_minutes_before"]),
                    now,
                ),
            )
    sync_res = None
    if req.sync_to_band:
        sync_res = await sync_band_calendar()
    db.log_action("web", "import_ics", "ok", f"imported={len(events[:50])} synced={bool(sync_res)}")
    return {"ok": True, "imported": len(events[:50]), "sync_result": sync_res}


@router.get("/api/routines")
async def list_routines() -> Dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM routines ORDER BY time ASC, id ASC").fetchall()
        return {"ok": True, "routines": [dict(r) for r in rows]}


@router.post("/api/routines")
async def create_routine(req: RoutineReq) -> Dict[str, Any]:
    try:
        _, _, hhmm = parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = normalize_mode(req.mode)
    msg = req.message.strip() or req.title.strip()
    with db.transaction() as conn:
        cur = conn.execute(
            "INSERT INTO routines (time, title, message, mode, vibrate, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (hhmm, req.title.strip(), msg, mode, int(req.vibrate), int(req.enabled), now_str()),
        )
        row = conn.execute("SELECT * FROM routines WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {"ok": True, "routine": dict(row)}


@router.put("/api/routines/{routine_id}")
async def update_routine(routine_id: int, req: RoutineReq) -> Dict[str, Any]:
    try:
        _, _, hhmm = parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = normalize_mode(req.mode)
    msg = req.message.strip() or req.title.strip()
    with db.transaction() as conn:
        conn.execute(
            "UPDATE routines SET time = ?, title = ?, message = ?, mode = ?, vibrate = ?, enabled = ? WHERE id = ?",
            (hhmm, req.title.strip(), msg, mode, int(req.vibrate), int(req.enabled), routine_id),
        )
        row = conn.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="日程不存在")
        return {"ok": True, "routine": dict(row)}


@router.delete("/api/routines/{routine_id}")
async def delete_routine(routine_id: int) -> Dict[str, Any]:
    with db.transaction() as conn:
        conn.execute("DELETE FROM routines WHERE id = ?", (routine_id,))
    return {"ok": True, "deleted_id": routine_id}


@router.post("/api/routines/import")
async def import_routines(req: BatchTextReq) -> Dict[str, Any]:
    try:
        items = parse_batch_text(req.content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not items:
        raise HTTPException(status_code=400, detail="没有可导入的日程")
    now = now_str()
    with db.transaction() as conn:
        if req.replace_existing:
            conn.execute("DELETE FROM routines")
        for it in items:
            conn.execute(
                "INSERT INTO routines (time, title, message, mode, vibrate, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (it["time"], it["label"], it["message"], it["mode"], int(it["vibrate"]), int(it["enabled"]), now),
            )
        rows = conn.execute("SELECT * FROM routines ORDER BY time ASC, id ASC").fetchall()
    db.log_action("web", "import_routines", "ok", f"imported {len(items)} routines")
    return {"ok": True, "imported": len(items), "routines": [dict(r) for r in rows]}


@router.post("/api/routines/{routine_id}/test")
async def test_routine(routine_id: int) -> Dict[str, Any]:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="日程不存在")
    try:
        res = await fire_routine(row, source="manual_test")
        return {"ok": True, "result": res}
    except Exception as exc:
        db.log_action("manual_test", f"routine:{row['time']} {row['title']}", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/api/schedule")
async def get_unified_schedule(include_band: bool = False) -> Dict[str, Any]:
    band_warning: Optional[str] = None
    if include_band:
        try:
            async def _fetch(band: MiBandV2Session) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
                al = await band.get_alarms()
                rm = await band.get_reminders()
                return list(al.get("alarms") or []), list(rm.get("reminders") or [])

            alarms_live, rems_live = await band_manager.run(_fetch)
            app_state.cached_band_alarms = alarms_live
            app_state.cached_band_reminders = rems_live
        except Exception as exc:
            band_warning = str(exc)

    cached_alarms, cached_reminders = app_state.get_cached_band_schedules()
    with db.connect() as conn:
        rt_rows = conn.execute("SELECT * FROM routines ORDER BY time ASC, id ASC").fetchall()
        cal_rows = conn.execute("SELECT * FROM calendar_events ORDER BY start_time ASC, id ASC").fetchall()
        cal_payload = build_unified_band_calendar_payload(conn, expand_days=3)

    items: List[Dict[str, Any]] = []
    linked_alarm_ids: set[int] = set()

    for r in rt_rows:
        it = format_routine_schedule_item(r)
        items.append(it)
        if it.get("band_alarm_id") is not None:
            linked_alarm_ids.add(int(it["band_alarm_id"]))

    for r in cal_rows:
        it = format_event_schedule_item(r)
        items.append(it)
        if it.get("band_alarm_id") is not None:
            linked_alarm_ids.add(int(it["band_alarm_id"]))

    for a in cached_alarms:
        aid = a.get("id")
        if aid is not None and int(aid) in linked_alarm_ids:
            continue
        items.append(
            {
                "uid": f"band_alarm:{aid}",
                "kind": "band_alarm",
                "id": aid,
                "title": str(a.get("label") or "手环闹钟"),
                "message": "手环原生硬件闹钟",
                "location": "",
                "time": str(a.get("time") or "07:30"),
                "end_time": "",
                "mode": str(a.get("mode") or "everyday"),
                "week_days": int(a.get("week_days") or 0),
                "start_time": "",
                "event_end_time": "",
                "date": "",
                "all_day": False,
                "notify_minutes_before": 0,
                "sync_calendar": False,
                "sync_alarm": True,
                "band_alarm_id": aid,
                "push_notify": False,
                "vibrate": True,
                "enabled": bool(a.get("enabled", True)),
                "source": "band_native",
            }
        )

    for rem in cached_reminders:
        rid = rem.get("id")
        items.append(
            {
                "uid": f"band_reminder:{rid}",
                "kind": "band_reminder",
                "id": rid,
                "title": str(rem.get("title") or "手环日程"),
                "message": f"{rem.get('date', '')} {rem.get('time', '')}".strip(),
                "location": "",
                "time": str(rem.get("time") or "09:00"),
                "end_time": "",
                "mode": str(rem.get("mode") or "once"),
                "week_days": 0,
                "start_time": f"{rem.get('date', '')} {rem.get('time', '')}".strip(),
                "event_end_time": "",
                "date": str(rem.get("date") or ""),
                "all_day": False,
                "notify_minutes_before": 0,
                "sync_calendar": True,
                "sync_alarm": False,
                "band_alarm_id": None,
                "push_notify": False,
                "vibrate": True,
                "enabled": True,
                "source": "band_native",
            }
        )

    now = now_dt()
    now_hhmm = now.strftime("%H:%M")
    today_str = now.strftime("%Y-%m-%d")
    now_full = now.strftime("%Y-%m-%d %H:%M")
    tomorrow_dt = now + datetime.timedelta(days=1)

    def _sort_key(it: Dict[str, Any]) -> Tuple[int, str, str]:
        if it["kind"] == "event":
            return (1 if it["date"] == today_str else 2, it["start_time"] or "9999", it["title"])
        return (0, it["time"] or "99:99", it["title"])

    items.sort(key=_sort_key)

    today_upcoming: List[Tuple[str, Dict[str, Any]]] = []
    tomorrow_candidates: List[Tuple[str, Dict[str, Any]]] = []
    for it in items:
        if not it.get("enabled"):
            continue
        if it["kind"] in ("recurring", "band_alarm"):
            if routine_matches_day(it["mode"], now, it.get("week_days", 0)) and it["time"] >= now_hhmm:
                today_upcoming.append((it["time"], it))
            elif routine_matches_day(it["mode"], tomorrow_dt, it.get("week_days", 0)):
                tomorrow_candidates.append((it["time"], it))
        elif it["kind"] in ("event", "band_reminder"):
            st = it.get("start_time") or ""
            if st[:10] == today_str and st >= now_full:
                today_upcoming.append((it["time"], it))

    next_item = None
    if today_upcoming:
        today_upcoming.sort(key=lambda x: x[0])
        n = today_upcoming[0][1]
        next_item = {"time": n["time"], "title": n["title"], "day": "今日"}
    elif tomorrow_candidates:
        tomorrow_candidates.sort(key=lambda x: x[0])
        n = tomorrow_candidates[0][1]
        next_item = {"time": n["time"], "title": n["title"], "day": "明日"}

    pending_local_alarms = sum(
        1 for it in items if it["source"] == "local" and it["sync_alarm"] and it.get("band_alarm_id") is None
    )
    alarm_count = (len(cached_alarms) + pending_local_alarms) if cached_alarms else sum(
        1 for it in items if it.get("sync_alarm")
    )

    summary = {
        "total_count": len(items),
        "enabled_count": sum(1 for it in items if it.get("enabled")),
        "recurring_count": sum(1 for it in items if it["kind"] == "recurring"),
        "event_count": sum(1 for it in items if it["kind"] == "event"),
        "native_count": sum(1 for it in items if it["source"] == "band_native"),
        "alarm_count": alarm_count,
        "alarm_max": 10,
        "calendar_sync_count": len(cal_payload),
        "calendar_max": 50,
        "next_item": next_item,
    }
    return {
        "ok": True,
        "items": items,
        "summary": summary,
        "band_alarms": cached_alarms,
        "band_reminders": cached_reminders,
        "band_warning": band_warning,
    }


@router.post("/api/schedule")
async def create_unified_schedule(req: UnifiedScheduleReq) -> Dict[str, Any]:
    kind = (req.kind or "recurring").strip().lower()
    if kind not in ("recurring", "event"):
        raise HTTPException(status_code=400, detail=f"不支持的新建类型: {kind}")

    title = req.title.strip() or "日程"
    msg = req.message.strip() or title
    band_warning: Optional[str] = None

    if kind == "recurring":
        try:
            _, _, hhmm = parse_hhmm(req.time or "09:00")
            end_hhmm = parse_hhmm(req.end_time)[2] if req.end_time.strip() else ""
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mode = normalize_mode(req.mode)
        week_days = int(req.week_days or 0) if mode == "custom" else (96 if mode == "weekend" else 0)
        with db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO routines (
                    time, end_time, title, message, mode, week_days,
                    sync_calendar, sync_alarm, band_alarm_id, push_notify,
                    notify_minutes_before, vibrate, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hhmm,
                    end_hhmm,
                    title,
                    msg,
                    mode,
                    week_days,
                    int(req.sync_calendar),
                    int(req.sync_alarm),
                    None,
                    int(req.push_notify),
                    max(0, int(req.notify_minutes_before)),
                    int(req.vibrate),
                    int(req.enabled),
                    now_str(),
                ),
            )
            item_id = cur.lastrowid

        if req.sync_alarm:
            alarm_id, band_warning = await sync_item_hardware_alarm(
                hhmm, title, mode, week_days, True, bool(req.enabled), None
            )
            if alarm_id is not None:
                with db.transaction() as conn2:
                    conn2.execute("UPDATE routines SET band_alarm_id = ? WHERE id = ?", (alarm_id, item_id))

        with db.connect() as conn3:
            row = conn3.execute("SELECT * FROM routines WHERE id = ?", (item_id,)).fetchone()
            return {"ok": True, "item": format_routine_schedule_item(row), "band_warning": band_warning}

    try:
        start_s = normalize_dt_str(req.start_time)
        end_raw = req.event_end_time.strip()
        if end_raw:
            end_s = normalize_dt_str(end_raw)
        else:
            end_s = (parse_dt(start_s) + datetime.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with db.transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO calendar_events (
                title, description, location, start_time, end_time, all_day,
                notify_minutes_before, sync_calendar, sync_alarm, band_alarm_id,
                push_notify, vibrate, enabled, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                title,
                req.message.strip(),
                req.location.strip(),
                start_s,
                end_s,
                int(req.all_day),
                max(0, int(req.notify_minutes_before)),
                int(req.sync_calendar),
                int(req.sync_alarm),
                None,
                int(req.push_notify),
                int(req.vibrate),
                int(req.enabled),
                now_str(),
            ),
        )
        item_id = cur.lastrowid

    if req.sync_alarm:
        ev_hhmm = start_s[11:16] if len(start_s) >= 16 else "09:00"
        alarm_id, band_warning = await sync_item_hardware_alarm(
            ev_hhmm, title, "once", 0, True, bool(req.enabled), None
        )
        if alarm_id is not None:
            with db.transaction() as conn2:
                conn2.execute("UPDATE calendar_events SET band_alarm_id = ? WHERE id = ?", (alarm_id, item_id))

    with db.connect() as conn3:
        row = conn3.execute("SELECT * FROM calendar_events WHERE id = ?", (item_id,)).fetchone()
        return {"ok": True, "item": format_event_schedule_item(row), "band_warning": band_warning}


@router.put("/api/schedule/{kind}/{item_id}")
async def update_unified_schedule(kind: str, item_id: int, req: UnifiedScheduleReq) -> Dict[str, Any]:
    kind = kind.strip().lower()
    title = req.title.strip() or "日程"
    band_warning: Optional[str] = None

    if kind == "recurring":
        try:
            _, _, hhmm = parse_hhmm(req.time or "09:00")
            end_hhmm = parse_hhmm(req.end_time)[2] if req.end_time.strip() else ""
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        mode = normalize_mode(req.mode)
        week_days = int(req.week_days or 0) if mode == "custom" else (96 if mode == "weekend" else 0)
        msg = req.message.strip() or title

        with db.transaction() as conn:
            old_row = conn.execute("SELECT * FROM routines WHERE id = ?", (item_id,)).fetchone()
            if not old_row:
                raise HTTPException(status_code=404, detail="日程不存在")
            cur_alarm_id = old_row["band_alarm_id"] if "band_alarm_id" in old_row.keys() else None
            conn.execute(
                """
                UPDATE routines
                SET time = ?, end_time = ?, title = ?, message = ?, mode = ?, week_days = ?,
                    sync_calendar = ?, sync_alarm = ?, push_notify = ?,
                    notify_minutes_before = ?, vibrate = ?, enabled = ?
                WHERE id = ?
                """,
                (
                    hhmm,
                    end_hhmm,
                    title,
                    msg,
                    mode,
                    week_days,
                    int(req.sync_calendar),
                    int(req.sync_alarm),
                    int(req.push_notify),
                    max(0, int(req.notify_minutes_before)),
                    int(req.vibrate),
                    int(req.enabled),
                    item_id,
                ),
            )

        if req.sync_alarm or cur_alarm_id is not None:
            new_alarm_id, band_warning = await sync_item_hardware_alarm(
                hhmm, title, mode, week_days, bool(req.sync_alarm), bool(req.enabled), cur_alarm_id
            )
            with db.transaction() as conn2:
                conn2.execute("UPDATE routines SET band_alarm_id = ? WHERE id = ?", (new_alarm_id, item_id))

        with db.connect() as conn3:
            row = conn3.execute("SELECT * FROM routines WHERE id = ?", (item_id,)).fetchone()
            return {"ok": True, "item": format_routine_schedule_item(row), "band_warning": band_warning}

    if kind == "event":
        try:
            start_s = normalize_dt_str(req.start_time)
            end_raw = req.event_end_time.strip()
            end_s = normalize_dt_str(end_raw) if end_raw else (parse_dt(start_s) + datetime.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with db.transaction() as conn:
            old_row = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (item_id,)).fetchone()
            if not old_row:
                raise HTTPException(status_code=404, detail="日历事件不存在")
            cur_alarm_id = old_row["band_alarm_id"] if "band_alarm_id" in old_row.keys() else None
            conn.execute(
                """
                UPDATE calendar_events
                SET title = ?, description = ?, location = ?, start_time = ?, end_time = ?,
                    all_day = ?, notify_minutes_before = ?, sync_calendar = ?, sync_alarm = ?,
                    push_notify = ?, vibrate = ?, enabled = ?
                WHERE id = ?
                """,
                (
                    title,
                    req.message.strip(),
                    req.location.strip(),
                    start_s,
                    end_s,
                    int(req.all_day),
                    max(0, int(req.notify_minutes_before)),
                    int(req.sync_calendar),
                    int(req.sync_alarm),
                    int(req.push_notify),
                    int(req.vibrate),
                    int(req.enabled),
                    item_id,
                ),
            )

        if req.sync_alarm or cur_alarm_id is not None:
            ev_hhmm = start_s[11:16] if len(start_s) >= 16 else "09:00"
            new_alarm_id, band_warning = await sync_item_hardware_alarm(
                ev_hhmm, title, "once", 0, bool(req.sync_alarm), bool(req.enabled), cur_alarm_id
            )
            with db.transaction() as conn2:
                conn2.execute("UPDATE calendar_events SET band_alarm_id = ? WHERE id = ?", (new_alarm_id, item_id))

        with db.connect() as conn3:
            row = conn3.execute("SELECT * FROM calendar_events WHERE id = ?", (item_id,)).fetchone()
            return {"ok": True, "item": format_event_schedule_item(row), "band_warning": band_warning}

    if kind == "band_alarm":
        try:
            h, m, _ = parse_hhmm(req.time or "07:30")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        b_mode, b_wd = to_band_alarm_mode(req.mode, req.week_days)

        async def _upd_alarm(band: MiBandV2Session) -> List[Dict[str, Any]]:
            await band.update_alarm(item_id, h, m, title[:24], b_mode, b_wd, bool(req.enabled))
            listed = await band.get_alarms()
            return list(listed.get("alarms") or [])

        app_state.cached_band_alarms = await run_band_op("update_band_alarm", _upd_alarm, source=None)
        return {"ok": True, "band_alarms": app_state.cached_band_alarms}

    if kind == "band_reminder":
        try:
            d_str = parse_date_str(req.date or now_dt().strftime("%Y-%m-%d"))
            _, _, t_str = parse_hhmm(req.time or "09:00")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        r_mode = normalize_mode(req.mode, default="once")

        async def _upd_rem(band: MiBandV2Session) -> List[Dict[str, Any]]:
            await band.update_reminder(item_id, d_str, t_str, title[:32], r_mode, None)
            listed = await band.get_reminders()
            return list(listed.get("reminders") or [])

        app_state.cached_band_reminders = await run_band_op("update_band_reminder", _upd_rem, source=None)
        return {"ok": True, "band_reminders": app_state.cached_band_reminders}

    raise HTTPException(status_code=400, detail=f"未知日程类型: {kind}")


@router.delete("/api/schedule/{kind}/{item_id}")
async def delete_unified_schedule(kind: str, item_id: int) -> Dict[str, Any]:
    kind = kind.strip().lower()
    band_warning: Optional[str] = None

    if kind in ("recurring", "event"):
        tbl = "routines" if kind == "recurring" else "calendar_events"
        with db.transaction() as conn:
            row = conn.execute(f"SELECT band_alarm_id FROM {tbl} WHERE id = ?", (item_id,)).fetchone()
            alarm_id = row["band_alarm_id"] if (row and "band_alarm_id" in row.keys()) else None
            conn.execute(f"DELETE FROM {tbl} WHERE id = ?", (item_id,))

        if alarm_id is not None:
            try:
                async def _del_linked(band: MiBandV2Session) -> List[Dict[str, Any]]:
                    with contextlib.suppress(Exception):
                        await band.remove_alarm(int(alarm_id))
                    listed = await band.get_alarms()
                    return list(listed.get("alarms") or [])

                app_state.cached_band_alarms = await band_manager.run(_del_linked)
            except Exception as exc:
                band_warning = str(exc)
        return {"ok": True, "deleted_id": item_id, "kind": kind, "band_warning": band_warning}

    if kind == "band_alarm":
        async def _del_native_alarm(band: MiBandV2Session) -> List[Dict[str, Any]]:
            await band.remove_alarm(item_id)
            listed = await band.get_alarms()
            return list(listed.get("alarms") or [])

        app_state.cached_band_alarms = await run_band_op("delete_band_alarm", _del_native_alarm, source=None)
        with db.transaction() as conn:
            conn.execute("UPDATE routines SET band_alarm_id = NULL, sync_alarm = 0 WHERE band_alarm_id = ?", (item_id,))
            conn.execute("UPDATE calendar_events SET band_alarm_id = NULL, sync_alarm = 0 WHERE band_alarm_id = ?", (item_id,))
        return {"ok": True, "deleted_id": item_id, "kind": kind}

    if kind == "band_reminder":
        async def _del_native_rem(band: MiBandV2Session) -> List[Dict[str, Any]]:
            await band.remove_reminder(item_id)
            listed = await band.get_reminders()
            return list(listed.get("reminders") or [])

        app_state.cached_band_reminders = await run_band_op("delete_band_reminder", _del_native_rem, source=None)
        return {"ok": True, "deleted_id": item_id, "kind": kind}

    raise HTTPException(status_code=400, detail=f"未知日程类型: {kind}")


@router.post("/api/schedule/sync-band")
async def sync_unified_schedule_to_band() -> Dict[str, Any]:
    require_band_creds()
    with db.connect() as conn:
        rt_rows = conn.execute(
            "SELECT * FROM routines WHERE COALESCE(sync_alarm, 0) = 1 OR band_alarm_id IS NOT NULL ORDER BY time ASC, id ASC"
        ).fetchall()
        cal_rows = conn.execute(
            "SELECT * FROM calendar_events WHERE COALESCE(sync_alarm, 0) = 1 OR band_alarm_id IS NOT NULL ORDER BY start_time ASC, id ASC"
        ).fetchall()
        cal_payload = build_unified_band_calendar_payload(conn, expand_days=3)

    async def _do_sync(band: MiBandV2Session) -> Dict[str, Any]:
        warnings: List[str] = []
        existing = await band.get_alarms()
        existing_alarms = list(existing.get("alarms") or [])
        existing_ids = {int(a["id"]) for a in existing_alarms if a.get("id") is not None}
        max_clocks = int(existing.get("max_clocks") or 10)

        updates: List[Tuple[str, Optional[int], int]] = []
        alarms_synced = 0

        async def _reconcile(
            tbl: str,
            row_id: int,
            hhmm: str,
            title: str,
            mode: str,
            week_days: int,
            want_alarm: bool,
            enabled: bool,
            cur_aid: Optional[int],
        ) -> None:
            nonlocal alarms_synced
            cur_id = int(cur_aid) if cur_aid is not None else None
            if not want_alarm:
                if cur_id is not None and cur_id in existing_ids:
                    with contextlib.suppress(Exception):
                        await band.remove_alarm(cur_id)
                        existing_ids.discard(cur_id)
                        await asyncio.sleep(0.1)
                updates.append((tbl, None, row_id))
                return

            try:
                h, m, fmt_hhmm = parse_hhmm(hhmm)
            except Exception as exc:
                warnings.append(f"{title}: {exc}")
                return
            b_mode, b_wd = to_band_alarm_mode(mode, week_days)
            short_label = (title or "闹钟").strip()[:24]

            if cur_id is not None and cur_id in existing_ids:
                try:
                    await band.update_alarm(cur_id, h, m, short_label, b_mode, b_wd, enabled)
                    alarms_synced += 1
                    updates.append((tbl, cur_id, row_id))
                    await asyncio.sleep(0.1)
                    return
                except Exception as exc:
                    warnings.append(f"更新闹钟 {short_label} 失败，尝试重建: {exc}")

            matched_existing = [
                a for a in existing_alarms
                if a.get("time") == fmt_hhmm and (a.get("label") or "") == short_label and a.get("id") is not None
            ]
            if matched_existing:
                mid = int(matched_existing[0]["id"])
                try:
                    await band.update_alarm(mid, h, m, short_label, b_mode, b_wd, enabled)
                    alarms_synced += 1
                    updates.append((tbl, mid, row_id))
                    await asyncio.sleep(0.1)
                    return
                except Exception:
                    pass

            if len(existing_ids) >= max_clocks:
                warnings.append(f"手环硬件闹钟已达上限 ({max_clocks})，跳过「{short_label}」")
                updates.append((tbl, None, row_id))
                return

            try:
                add_res = await band.add_alarm(h, m, short_label, b_mode, b_wd, enabled)
                new_id = (add_res.get("alarm") or {}).get("id")
                await asyncio.sleep(0.12)
                if new_id is None:
                    refreshed = await band.get_alarms()
                    for a in refreshed.get("alarms") or []:
                        aid = a.get("id")
                        if aid is not None and int(aid) not in existing_ids and a.get("time") == fmt_hhmm:
                            new_id = int(aid)
                            break
                if new_id is not None:
                    existing_ids.add(int(new_id))
                    updates.append((tbl, int(new_id), row_id))
                alarms_synced += 1
            except Exception as exc:
                warnings.append(f"写入闹钟 {short_label} 失败: {exc}")

        for r in rt_rows:
            await _reconcile(
                "routines",
                int(r["id"]),
                str(r["time"]),
                str(r["title"]),
                str(r["mode"]),
                int(r["week_days"] or 0) if "week_days" in r.keys() else 0,
                bool(r["sync_alarm"]) if "sync_alarm" in r.keys() else False,
                bool(r["enabled"]),
                r["band_alarm_id"] if "band_alarm_id" in r.keys() else None,
            )

        for r in cal_rows:
            st = str(r["start_time"] or "")
            ev_hhmm = st[11:16] if len(st) >= 16 else "09:00"
            await _reconcile(
                "calendar_events",
                int(r["id"]),
                ev_hhmm,
                str(r["title"]),
                "once",
                0,
                bool(r["sync_alarm"]) if "sync_alarm" in r.keys() else False,
                bool(r["enabled"]),
                r["band_alarm_id"] if "band_alarm_id" in r.keys() else None,
            )

        cal_res = await band.sync_calendar(cal_payload, disabled=False)
        final_alarms = await band.get_alarms()
        final_rems = await band.get_reminders()
        return {
            "updates": updates,
            "alarms_synced": alarms_synced,
            "calendar_synced": int(cal_res.get("synced_count") or 0),
            "calendar_ack": bool(cal_res.get("ack_received")),
            "band_alarms": list(final_alarms.get("alarms") or []),
            "band_reminders": list(final_rems.get("reminders") or []),
            "warnings": warnings,
        }

    res = await run_band_op("schedule_sync_band", _do_sync)
    with db.transaction() as conn2:
        for tbl, aid, rid in res["updates"]:
            conn2.execute(f"UPDATE {tbl} SET band_alarm_id = ? WHERE id = ?", (aid, rid))

    app_state.cached_band_alarms = res["band_alarms"]
    app_state.cached_band_reminders = res["band_reminders"]
    db.log_action(
        "web",
        "schedule_sync_band",
        "ok",
        f"alarms={res['alarms_synced']} calendar={res['calendar_synced']} warnings={len(res['warnings'])}",
    )
    return {
        "ok": True,
        "alarms_synced": res["alarms_synced"],
        "calendar_synced": res["calendar_synced"],
        "calendar_ack": res["calendar_ack"],
        "band_alarms": res["band_alarms"],
        "band_reminders": res["band_reminders"],
        "warnings": res["warnings"],
    }


@router.post("/api/schedule/batch")
async def batch_import_unified_schedule(req: UnifiedBatchReq) -> Dict[str, Any]:
    try:
        items = parse_batch_text(req.content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not items:
        raise HTTPException(status_code=400, detail="没有可导入的日程")

    now = now_str()
    with db.transaction() as conn:
        if req.replace_existing:
            conn.execute("DELETE FROM routines")
        for it in items:
            mode = it["mode"]
            wd = 96 if mode == "weekend" else 0
            conn.execute(
                """
                INSERT INTO routines (
                    time, end_time, title, message, mode, week_days,
                    sync_calendar, sync_alarm, band_alarm_id, push_notify,
                    notify_minutes_before, vibrate, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    it["time"],
                    "",
                    it["label"],
                    it["message"],
                    mode,
                    wd,
                    int(req.sync_calendar),
                    int(req.sync_alarm),
                    None,
                    int(req.push_notify),
                    5,
                    int(req.vibrate),
                    int(it["enabled"]),
                    now,
                ),
            )

    db.log_action("web", "schedule_batch", "ok", f"imported {len(items)} schedule items")
    return {"ok": True, "imported": len(items)}
