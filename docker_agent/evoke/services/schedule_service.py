from __future__ import annotations

import asyncio
import contextlib
import csv
import datetime
import io
import json
import re
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from icalendar import Calendar

from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.services.band_manager import band_manager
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


def parse_batch_text(raw_text: str) -> List[Dict[str, Any]]:
    text = raw_text.strip()
    if not text:
        return []

    if text.startswith("["):
        arr = json.loads(text)
        if not isinstance(arr, list):
            raise ValueError("JSON 批量内容必须是数组")
        items: List[Dict[str, Any]] = []
        for idx, obj in enumerate(arr):
            if not isinstance(obj, dict):
                raise ValueError(f"JSON 第 {idx + 1} 项不是对象")
            h, m, hhmm = parse_hhmm(str(obj.get("time", "")))
            label = str(obj.get("label") or obj.get("title") or "提醒").strip()
            message = str(obj.get("message") or label).strip()
            mode = normalize_mode(str(obj.get("mode", "everyday")))
            enabled = bool(obj.get("enabled", True))
            vibrate = bool(obj.get("vibrate", False))
            items.append(
                {
                    "hour": h,
                    "minute": m,
                    "time": hhmm,
                    "label": label,
                    "message": message,
                    "mode": mode,
                    "enabled": enabled,
                    "vibrate": vibrate,
                }
            )
        return items

    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return []

    if lines[0].lower().startswith("time,"):
        items = []
        reader = csv.DictReader(io.StringIO("\n".join(lines)))
        for row in reader:
            h, m, hhmm = parse_hhmm(row.get("time", ""))
            label = (row.get("label") or row.get("title") or "提醒").strip()
            message = (row.get("message") or label).strip()
            mode = normalize_mode(row.get("mode"))
            enabled_raw = str(row.get("enabled", "true")).strip().lower()
            enabled = enabled_raw not in ("0", "false", "no", "off", "禁用")
            items.append(
                {
                    "hour": h,
                    "minute": m,
                    "time": hhmm,
                    "label": label,
                    "message": message,
                    "mode": mode,
                    "enabled": enabled,
                    "vibrate": False,
                }
            )
        return items

    items = []
    for ln in lines:
        if "," in ln and "|" not in ln:
            parts = [p.strip() for p in ln.split(",")]
            h, m, hhmm = parse_hhmm(parts[0])
            label = parts[1] if len(parts) > 1 and parts[1] else "提醒"
            mode = normalize_mode(parts[2] if len(parts) > 2 else None)
            enabled = True
            if len(parts) > 3:
                enabled = parts[3].lower() not in ("0", "false", "no", "off", "禁用")
            items.append(
                {
                    "hour": h,
                    "minute": m,
                    "time": hhmm,
                    "label": label,
                    "message": label,
                    "mode": mode,
                    "enabled": enabled,
                    "vibrate": False,
                }
            )
            continue

        left, right = (ln.split("|", 1) + [""])[:2]
        m = re.match(r"^\s*(\d{1,2}[:：]\d{1,2})\s*(.*)$", left.strip())
        if not m:
            raise ValueError(f"无法解析行: {ln}")
        h, mn, hhmm = parse_hhmm(m.group(1))
        label = m.group(2).strip() or "提醒"
        mode = normalize_mode(right.strip() if right else None)
        items.append(
            {
                "hour": h,
                "minute": mn,
                "time": hhmm,
                "label": label,
                "message": label,
                "mode": mode,
                "enabled": True,
                "vibrate": False,
            }
        )
    return items


def _ical_dt_to_local(val: Any) -> Tuple[str, bool, datetime.datetime]:
    """Convert an icalendar vDDDTypes value to (YYYY-MM-DD HH:MM, is_all_day, naive_dt)."""
    dt_obj = val.dt if hasattr(val, "dt") else val
    if isinstance(dt_obj, datetime.datetime):
        if dt_obj.tzinfo is not None:
            dt_obj = dt_obj.astimezone().replace(tzinfo=None)
        return dt_obj.strftime("%Y-%m-%d %H:%M"), False, dt_obj
    if isinstance(dt_obj, datetime.date):
        dt_full = datetime.datetime.combine(dt_obj, datetime.time(0, 0))
        return dt_full.strftime("%Y-%m-%d 00:00"), True, dt_full
    s = normalize_dt_str(str(dt_obj))
    return s, False, parse_dt(s)


def parse_ics_events(content: str) -> List[Dict[str, Any]]:
    """Parse RFC 5545 .ics calendar text using `icalendar` library."""
    cal = Calendar.from_ical(content)
    events: List[Dict[str, Any]] = []
    for comp in cal.walk("VEVENT"):
        summary_prop = comp.get("SUMMARY")
        dtstart_prop = comp.get("DTSTART")
        if summary_prop is None or dtstart_prop is None:
            continue
        start_s, all_day, dt_start = _ical_dt_to_local(dtstart_prop)
        dtend_prop = comp.get("DTEND")
        duration_prop = comp.get("DURATION")
        if dtend_prop is not None:
            end_s, _, _ = _ical_dt_to_local(dtend_prop)
        elif duration_prop is not None and hasattr(duration_prop, "dt"):
            end_s = (dt_start + duration_prop.dt).strftime("%Y-%m-%d %H:%M")
        else:
            end_s = (dt_start + datetime.timedelta(hours=24 if all_day else 1)).strftime("%Y-%m-%d %H:%M")
        events.append(
            {
                "title": str(summary_prop).strip() or "日历日程",
                "description": str(comp.get("DESCRIPTION") or "").strip(),
                "location": str(comp.get("LOCATION") or "").strip(),
                "start_time": start_s,
                "end_time": end_s,
                "all_day": all_day,
                "notify_minutes_before": 10,
            }
        )
    return events


def routine_matches_day(mode: str, dt: datetime.datetime, week_days: int = 0) -> bool:
    wd = dt.weekday()
    if mode in ("everyday", "once"):
        return True
    if mode in ("workday", "mon_to_fri"):
        return wd < 5
    if mode == "weekend":
        return wd >= 5
    if mode == "custom":
        bits = int(week_days or 0)
        return True if bits == 0 else bool(bits & (1 << wd))
    return True


def to_band_alarm_mode(mode: str, week_days: int = 0) -> Tuple[str, int]:
    norm = normalize_mode(mode, default="everyday")
    if norm == "weekend":
        return "custom", 96
    if norm in ("everyday", "workday", "mon_to_fri", "once", "holiday", "custom"):
        return norm, int(week_days or 0)
    return "everyday", 0


def build_unified_band_calendar_payload(conn: sqlite3.Connection, expand_days: int = 3) -> List[Dict[str, Any]]:
    now = now_dt()
    today_date = now.date()
    today_start_str = today_date.strftime("%Y-%m-%d 00:00")
    payload: List[Dict[str, Any]] = []

    cal_rows = conn.execute(
        """
        SELECT * FROM calendar_events
        WHERE enabled = 1 AND COALESCE(sync_calendar, 1) = 1 AND end_time >= ?
        ORDER BY start_time ASC, id ASC LIMIT 50
        """,
        (today_start_str,),
    ).fetchall()
    for r in cal_rows:
        try:
            start_ts = int(parse_dt(r["start_time"]).timestamp())
            end_ts = int(parse_dt(r["end_time"]).timestamp())
        except Exception:
            continue
        if end_ts < start_ts:
            end_ts = start_ts + 1800
        payload.append(
            {
                "title": r["title"],
                "description": r["description"],
                "location": r["location"],
                "start": start_ts,
                "end": end_ts,
                "all_day": bool(r["all_day"]),
                "notify_minutes_before": int(r["notify_minutes_before"] if r["notify_minutes_before"] is not None else 10),
            }
        )

    rt_rows = conn.execute(
        """
        SELECT * FROM routines
        WHERE enabled = 1 AND COALESCE(sync_calendar, 1) = 1
        ORDER BY time ASC, id ASC
        """
    ).fetchall()
    for offset in range(max(1, expand_days)):
        day_date = today_date + datetime.timedelta(days=offset)
        day_dt = datetime.datetime.combine(day_date, datetime.time(0, 0))
        for r in rt_rows:
            mode = str(r["mode"] or "everyday")
            if offset > 0 and mode == "once":
                continue
            wd = int(r["week_days"] or 0) if "week_days" in r.keys() else 0
            if not routine_matches_day(mode, day_dt, wd):
                continue
            try:
                h, m, _ = parse_hhmm(str(r["time"]))
            except Exception:
                continue
            start_dt = day_dt.replace(hour=h, minute=m, second=0, microsecond=0)
            end_raw = str(r["end_time"] or "").strip() if "end_time" in r.keys() else ""
            if end_raw:
                try:
                    eh, em, _ = parse_hhmm(end_raw)
                    end_dt = day_dt.replace(hour=eh, minute=em, second=0, microsecond=0)
                    if end_dt <= start_dt:
                        end_dt += datetime.timedelta(days=1)
                    if (end_dt - start_dt).total_seconds() > 12 * 3600:
                        end_dt = start_dt + datetime.timedelta(minutes=45)
                except Exception:
                    end_dt = start_dt + datetime.timedelta(minutes=45)
            else:
                end_dt = start_dt + datetime.timedelta(minutes=45)
            notify_min = int(r["notify_minutes_before"]) if ("notify_minutes_before" in r.keys() and r["notify_minutes_before"] is not None) else 5
            payload.append(
                {
                    "title": str(r["title"] or "日程"),
                    "description": str(r["message"] or ""),
                    "location": "",
                    "start": int(start_dt.timestamp()),
                    "end": int(end_dt.timestamp()),
                    "all_day": False,
                    "notify_minutes_before": max(0, notify_min),
                }
            )

    payload.sort(key=lambda x: (x["start"], x["end"]))
    return payload[:50]


def format_routine_schedule_item(r: sqlite3.Row) -> Dict[str, Any]:
    d = dict(r)
    return {
        "uid": f"recurring:{d['id']}",
        "kind": "recurring",
        "id": d["id"],
        "title": d["title"],
        "message": d["message"],
        "location": "",
        "time": d["time"],
        "end_time": d.get("end_time", "") or "",
        "mode": d["mode"],
        "week_days": int(d.get("week_days") or 0),
        "start_time": "",
        "event_end_time": "",
        "date": "",
        "all_day": False,
        "notify_minutes_before": int(d["notify_minutes_before"]) if d.get("notify_minutes_before") is not None else 5,
        "sync_calendar": bool(d["sync_calendar"] if d.get("sync_calendar") is not None else 1),
        "sync_alarm": bool(d.get("sync_alarm") or 0),
        "band_alarm_id": d.get("band_alarm_id"),
        "push_notify": bool(d["push_notify"] if d.get("push_notify") is not None else 1),
        "vibrate": bool(d.get("vibrate") or 0),
        "enabled": bool(d.get("enabled")),
        "source": "local",
    }


def format_event_schedule_item(r: sqlite3.Row) -> Dict[str, Any]:
    d = dict(r)
    st = str(d.get("start_time") or "")
    en = str(d.get("end_time") or "")
    return {
        "uid": f"event:{d['id']}",
        "kind": "event",
        "id": d["id"],
        "title": d["title"],
        "message": d.get("description", "") or "",
        "location": d.get("location", "") or "",
        "time": st[11:16] if len(st) >= 16 else "09:00",
        "end_time": en[11:16] if len(en) >= 16 else "",
        "mode": "once",
        "week_days": 0,
        "start_time": st,
        "event_end_time": en,
        "date": st[:10] if len(st) >= 10 else "",
        "all_day": bool(d.get("all_day")),
        "notify_minutes_before": int(d.get("notify_minutes_before") if d.get("notify_minutes_before") is not None else 10),
        "sync_calendar": bool(d["sync_calendar"] if d.get("sync_calendar") is not None else 1),
        "sync_alarm": bool(d.get("sync_alarm") or 0),
        "band_alarm_id": d.get("band_alarm_id"),
        "push_notify": bool(d.get("push_notify") or 0),
        "vibrate": bool(d.get("vibrate") or 0),
        "enabled": bool(d.get("enabled")),
        "source": "local",
    }


async def sync_item_hardware_alarm(
    hhmm: str,
    title: str,
    mode: str,
    week_days: int,
    want_alarm: bool,
    enabled: bool,
    current_alarm_id: Optional[int],
) -> Tuple[Optional[int], Optional[str]]:
    if not want_alarm and current_alarm_id is None:
        return None, None
    try:
        h, m, fmt_hhmm = parse_hhmm(hhmm)
    except Exception as exc:
        return current_alarm_id, str(exc)

    b_mode, b_wd = to_band_alarm_mode(mode, week_days)
    short_label = (title or "闹钟").strip()[:24]

    async def _do(band: MiBandV2Session) -> Optional[int]:
        nonlocal current_alarm_id
        if not want_alarm:
            if current_alarm_id is not None:
                with contextlib.suppress(Exception):
                    await band.remove_alarm(int(current_alarm_id))
            await band.get_alarms()
            return None

        if current_alarm_id is not None:
            try:
                await band.update_alarm(int(current_alarm_id), h, m, short_label, b_mode, b_wd, enabled)
                await band.get_alarms()
                return int(current_alarm_id)
            except Exception:
                current_alarm_id = None

        add_res = await band.add_alarm(h, m, short_label, b_mode, b_wd, enabled)
        new_id = (add_res.get("alarm") or {}).get("id")
        listed = await band.get_alarms()
        alarms = listed.get("alarms") or []
        if new_id is None:
            matched = [a for a in alarms if a.get("time") == fmt_hhmm and (a.get("label") or "") == short_label]
            if not matched:
                matched = [a for a in alarms if a.get("time") == fmt_hhmm]
            if matched:
                new_id = matched[-1].get("id")
        return int(new_id) if new_id is not None else None

    try:
        async def _run_and_cache(band: MiBandV2Session) -> Tuple[Optional[int], List[Dict[str, Any]]]:
            res_id = await _do(band)
            listed = await band.get_alarms()
            return res_id, list(listed.get("alarms") or [])

        res_id, alarms_now = await band_manager.run(_run_and_cache)
        app_state.cached_band_alarms = alarms_now
        return res_id, None
    except Exception as exc:
        return current_alarm_id, str(exc)


async def fire_routine(row: sqlite3.Row, source: str = "scheduler") -> Dict[str, Any]:
    async def _do(band: MiBandV2Session) -> Dict[str, Any]:
        res = await band.send_notification(title=row["title"], message=row["message"], app_name="Person Evoke")
        if row["vibrate"]:
            await band.vibrate_motor(duration_ms=350, repeats=2, strength=100)
        return res

    res = await band_manager.run(_do)
    db.log_action(source, f"routine:{row['time']} {row['title']}", "ok", json.dumps(res, ensure_ascii=False))
    return res


async def fire_calendar_event(crow: sqlite3.Row, source: str = "scheduler") -> Dict[str, Any]:
    async def _do_cal(band: MiBandV2Session) -> Dict[str, Any]:
        msg = str(crow["description"] or "").strip() or str(crow["start_time"])
        res = await band.send_notification(title=str(crow["title"]), message=msg, app_name="Person Evoke")
        if crow["vibrate"]:
            await band.vibrate_motor(duration_ms=350, repeats=2, strength=100)
        return res

    res = await band_manager.run(_do_cal)
    db.log_action(source, f"calendar:{crow['start_time']} {crow['title']}", "ok", json.dumps(res, ensure_ascii=False))
    return res
