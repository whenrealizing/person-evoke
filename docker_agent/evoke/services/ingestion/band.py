"""Collect over BLE first. Commit a complete sample before publishing any notifications."""
from __future__ import annotations

import asyncio

from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.services.band_manager import alert_band, band_manager
from evoke.services.health_service import (
    evaluate_snapshot_anomalies, get_health_overview, save_health_snapshot, save_synced_health_data,
)
from evoke.services.study_service import sync_rpk_state_bg
from evoke.state import app_state, event_bus


def _save_snapshot(battery: dict | None, stats: dict | None) -> dict | None:
    with db.transaction() as conn:
        return save_health_snapshot(conn, battery, stats)


async def collect_snapshot(*, wait: float, monitor: bool, automatic: bool) -> dict:
    async def read(band: MiBandV2Session) -> tuple[dict, dict]:
        return await band.get_battery(), await band.get_realtime_stats(wait_sec=wait)

    bat, stats = await band_manager.run(read)
    snap = _save_snapshot(bat, stats)
    result = {"battery": bat, "stats": stats, "snapshot": snap, "alerts_triggered": []}
    if not monitor:
        return result

    anomalies = []
    if snap:
        if automatic:
            db.log_action(
                "agent_supervisor", "auto_collect", "ok",
                f"bat={snap.get('battery_percent')}% steps={snap.get('steps')} hr={snap.get('heart_rate_bpm')}",
            )
            event_bus.broadcast("snapshot_saved", snap)
        with db.connect() as conn:
            anomalies = evaluate_snapshot_anomalies(conn, snap, db.get_monitor_config(conn))
    for an in anomalies:
        await alert_band(an["title"], an["message"], level=an["level"], source="agent_supervisor")
        if automatic:
            event_bus.broadcast("alert_fired", an)
    return {**result, "snapshot": snap, "alerts_triggered": anomalies}


async def sync_all(wait: float) -> dict:
    state = await band_manager.run(lambda band: band.sync_all_state(stats_wait_sec=wait))
    snap = _save_snapshot(state.get("battery"), state.get("stats"))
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


async def sync_files(
    *, include_past: bool, max_files: int, automatic: bool,
) -> dict:
    sync_res = await band_manager.run(
        lambda band: band.sync_health_files(
            include_past=include_past, max_files=max_files, keep_on_device=True,
        ),
    )
    with db.transaction() as conn:
        saved = save_synced_health_data(conn, sync_res)
        ov = get_health_overview(conn, days=7, limit=200)
    event_bus.broadcast("health_synced", {"saved": saved, "overview": ov})
    if automatic:
        if saved.get("sleep_sessions_saved", 0) > 0:
            event_bus.broadcast("workbench_update", {"reason": "wakeup_sleep_synced"})
    else:
        db.log_action(
            "web",
            "health_sync",
            "ok",
            f"files={sync_res.get('files_fetched')}/{sync_res.get('files_discovered')} "
            f"daily={len(sync_res.get('daily_samples') or [])} "
            f"manual={len(sync_res.get('manual_samples') or [])} "
            f"sleep={len(sync_res.get('sleep_sessions') or [])}",
        )
    return {
        "ok": True,
        "sync": {
            "files_discovered": sync_res.get("files_discovered"),
            "files_selected": sync_res.get("files_selected"),
            "files_fetched": sync_res.get("files_fetched"),
            "daily_count": len(sync_res.get("daily_samples") or []),
            "manual_count": len(sync_res.get("manual_samples") or []),
            "sleep_count": len(sync_res.get("sleep_sessions") or []),
            "parse_errors": sync_res.get("parse_errors") or [],
            "latest": sync_res.get("latest"),
        },
        "saved": saved,
        "overview": ov,
    }
