"""Validate an entire import before replacing or appending schedule items."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List

from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.schemas.ingestion import Alarms, Calendar, Schedule
from evoke.services.band_manager import band_manager
from evoke.services.exceptions import DomainValidationError
from evoke.services.schedule_service import build_unified_band_calendar_payload, parse_batch_text, parse_ics_events
from evoke.utils import now_str


def import_calendar(req: Calendar) -> int:
    try:
        events = parse_ics_events(req.content)
    except Exception as exc:
        raise DomainValidationError(f".ics 解析失败: {exc}") from exc
    if not events:
        raise DomainValidationError("未在 .ics 中找到有效 VEVENT 日程")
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
    return len(events[:50])


def _items(content: str, empty: str = "没有可导入的日程") -> list[dict]:
    try:
        items = parse_batch_text(content)
    except Exception as exc:
        raise DomainValidationError(str(exc)) from exc
    if not items:
        raise DomainValidationError(empty)
    return items


def import_schedule(req: Schedule) -> dict:
    items = _items(req.content)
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


async def import_alarms(req: Alarms) -> dict:
    items = _items(req.content, "没有可导入的闹钟条目")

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

    results = await band_manager.run(_do)
    ok_count = sum(1 for r in results if r["ok"])
    db.log_action("web", "import_alarms", "ok", f"{ok_count}/{len(results)} imported")
    return {"ok": True, "imported": ok_count, "total": len(results), "results": results}


async def sync_calendar() -> dict:
    with db.connect() as conn:
        payload = build_unified_band_calendar_payload(conn, expand_days=3)
    return await band_manager.run(lambda band: band.sync_calendar(payload, disabled=False))
