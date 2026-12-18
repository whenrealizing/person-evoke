from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
from typing import Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from evoke.bridge_client import BridgeClient
from evoke.config import get_settings
from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.services.band_manager import alert_band, band_manager
from evoke.services.context_service import classify_mac_app, ingest_apple_shared_data, resolve_place_label
from evoke.services.health_service import (
    evaluate_snapshot_anomalies,
    get_health_overview,
    save_health_snapshot,
    save_synced_health_data,
    upsert_device_row,
)
from evoke.services.schedule_service import fire_calendar_event, fire_routine, routine_matches_day
from evoke.services.study_service import format_focus_session, push_focus_music_hud, sync_rpk_state_bg
from evoke.services.weather_service import sync_weather_to_band
from evoke.state import app_state, event_bus
from evoke.utils import normalize_mac, now_dt, parse_dt


async def job_routine_scheduler() -> None:
    try:
        now = now_dt()
        hhmm = now.strftime("%H:%M")
        dt_min = now.strftime("%Y-%m-%d %H:%M")
        today = now.strftime("%Y-%m-%d")
        with db.connect() as conn:
            due_rows = conn.execute(
                """
                SELECT * FROM routines
                WHERE enabled = 1 AND COALESCE(push_notify, 1) = 1 AND time = ?
                  AND (last_fired_date IS NULL OR last_fired_date != ?)
                """,
                (hhmm, today),
            ).fetchall()
            due_cal_rows = conn.execute(
                """
                SELECT * FROM calendar_events
                WHERE enabled = 1 AND COALESCE(push_notify, 0) = 1 AND substr(start_time, 1, 16) = ?
                  AND (last_fired_date IS NULL OR last_fired_date != ?)
                """,
                (dt_min, today),
            ).fetchall()

        for row in due_rows:
            wd = int(row["week_days"] or 0) if "week_days" in row.keys() else 0
            if not routine_matches_day(row["mode"], now, wd):
                continue
            try:
                await fire_routine(row, source="scheduler")
                with db.transaction() as conn2:
                    if row["mode"] == "once":
                        conn2.execute(
                            "UPDATE routines SET last_fired_date = ?, enabled = 0 WHERE id = ?",
                            (today, row["id"]),
                        )
                    else:
                        conn2.execute(
                            "UPDATE routines SET last_fired_date = ? WHERE id = ?",
                            (today, row["id"]),
                        )
            except Exception as exc:
                db.log_action("scheduler", f"routine:{row['time']} {row['title']}", "error", str(exc))

        for crow in due_cal_rows:
            try:
                await fire_calendar_event(crow, source="scheduler")
                with db.transaction() as conn2:
                    conn2.execute(
                        "UPDATE calendar_events SET last_fired_date = ? WHERE id = ?",
                        (today, crow["id"]),
                    )
            except Exception as exc:
                db.log_action("scheduler", f"calendar:{crow['start_time']} {crow['title']}", "error", str(exc))
    except Exception as exc:
        db.log_action("scheduler", "loop", "error", str(exc))


async def job_mac_context_poll() -> None:
    try:
        now = now_dt()
        now_s = now.strftime("%Y-%m-%d %H:%M:%S")
        start_10s = (now - datetime.timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S")
        with db.connect() as conn:
            cfg = db.get_monitor_config(conn)
            mac_poll_enabled = bool(cfg.get("mac_monitor_enabled", True))
            active_focus = conn.execute(
                "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
            ).fetchone()

        if not mac_poll_enabled:
            return

        apple_shared_refreshed = False
        async with BridgeClient() as client:
            win = await client.get_host_context()
            if not win.get("ok") and "unknown_cmd" in str(win.get("error", "")):
                win = await client.get_active_window()
            if app_state.last_apple_shared_sync_at is None or (now - app_state.last_apple_shared_sync_at).total_seconds() >= 300:
                app_state.last_apple_shared_sync_at = now
                try:
                    shared = await client.get_apple_shared_status()
                    if shared.get("ok"):
                        app_state.cached_apple_shared = shared
                        apple_shared_refreshed = True
                except Exception as exc:
                    db.log_action("agent_supervisor", "apple_shared_sync", "error", str(exc))

        if not win.get("ok"):
            return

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

        app_state.current_host_context = {
            "idle_sec": idle_sec,
            "screen_locked": screen_locked,
            "power": power_info,
            "network": {**net_info, "router_mac": router_mac},
            "hostname": hostname,
            "model": model,
            "updated_at": now_s,
        }

        cat, display_label = classify_mac_app(app_name, bundle_id, cfg, tab_title=tab_title, tab_url=tab_url)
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
            if apple_shared_refreshed and app_state.cached_apple_shared.get("fda_granted") and (
                app_state.cached_apple_shared.get("screen_time_today")
                or app_state.cached_apple_shared.get("rmadmin_devices")
                or app_state.cached_apple_shared.get("biome_devices")
            ):
                ingest_apple_shared_data(conn_a, app_state.cached_apple_shared)

            if is_idle:
                ev_type = "screen_lock" if screen_locked else "idle"
                ev_title = "锁屏" if screen_locked else "电脑空闲"
                conn_a.execute(
                    """
                    INSERT INTO telemetry_events (
                        event_id, device_id, source, event_type, app_name, bundle_id,
                        detail, category, location_label, started_at, ended_at, duration_sec, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"mac_{ev_type}_{now_s}",
                        "mac-local",
                        "mac_bridge",
                        ev_type,
                        ev_title,
                        "",
                        f"idle={round(idle_sec)}s",
                        "idle",
                        location_label,
                        start_10s,
                        now_s,
                        10,
                        json.dumps({"idle_sec": idle_sec, "screen_locked": screen_locked}, ensure_ascii=False),
                    ),
                )
            elif display_label:
                conn_a.execute(
                    "INSERT INTO app_activity (created_at, app_name, bundle_id, category, duration_sec) VALUES (?, ?, ?, ?, 10)",
                    (now_s, display_label, bundle_id, cat),
                )
                conn_a.execute(
                    """
                    INSERT INTO telemetry_events (
                        event_id, device_id, source, event_type, app_name, bundle_id,
                        detail, category, location_label, started_at, ended_at, duration_sec, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        f"mac_app_{now_s}",
                        "mac-local",
                        "mac_bridge",
                        "app_usage",
                        display_label,
                        bundle_id,
                        (tab_title or tab_url)[:240],
                        cat,
                        location_label,
                        start_10s,
                        now_s,
                        10,
                        json.dumps({"app_name": app_name, "tab_title": tab_title, "tab_url": tab_url}, ensure_ascii=False),
                    ),
                )

        changed = (
            display_label != app_state.current_mac_app.get("display_label")
            or cat != app_state.current_mac_app.get("category")
            or mac_status != app_state.current_mac_app.get("status")
        )
        app_state.current_mac_app = {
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

        if is_idle:
            app_state.distraction_streak_sec = 0
        elif active_focus is not None and cat == "distraction":
            app_state.distraction_streak_sec += 10
            grace_sec = max(10, int(cfg.get("distraction_grace_sec", 30)))
            cd_min = max(2, int(cfg.get("alert_cooldown_min", 15)) // 3)
            if app_state.distraction_streak_sec >= grace_sec and app_state.can_fire_rule("mac_distraction", cd_min):
                alert_obj = {
                    "level": "urgent" if active_focus["strictness"] == "strict" else "normal",
                    "title": f"摸鱼预警：{display_label}",
                    "message": f"专注「{active_focus['title']}」期间已连续在 {display_label} 停留 {app_state.distraction_streak_sec} 秒，请回到学习界面！",
                }
                try:
                    await alert_band(alert_obj["title"], alert_obj["message"], level=alert_obj["level"], source="agent_supervisor")
                    event_bus.broadcast("alert_fired", alert_obj)
                    await push_focus_music_hud()
                    asyncio.create_task(sync_rpk_state_bg(alert_text=alert_obj["title"]))
                except Exception as exc:
                    db.log_action("agent_supervisor", "alert_send", "error", str(exc))
        else:
            app_state.distraction_streak_sec = 0

        if changed or app_state.last_sse_app_push is None or (now - app_state.last_sse_app_push).total_seconds() >= 30:
            app_state.last_sse_app_push = now
            event_bus.broadcast(
                "activity_update",
                {**app_state.current_mac_app, "distraction_streak_sec": app_state.distraction_streak_sec},
            )
    except Exception:
        pass


async def job_study_supervision() -> None:
    try:
        now = now_dt()
        now_s = now.strftime("%Y-%m-%d %H:%M:%S")
        pending_alerts: List[Dict[str, str]] = []
        rpk_sync_alert: Optional[str] = None
        exited_deep_focus_auto = False
        new_cfg_auto: Optional[Dict[str, Any]] = None

        with db.connect() as conn:
            cfg = db.get_monitor_config(conn)
            if not cfg.get("study_supervision_enabled", True):
                return

            active_focus = conn.execute(
                "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if active_focus is not None:
                ends_dt = datetime.datetime.strptime(active_focus["ends_at"], "%Y-%m-%d %H:%M:%S")
                if now >= ends_dt:
                    conn.execute(
                        "UPDATE focus_sessions SET status = 'completed', checkin_pending_since = '' WHERE id = ?",
                        (active_focus["id"],),
                    )
                    conn.commit()
                    if cfg.get("active_scene") == "deep_focus":
                        new_cfg_auto = db.save_monitor_config(
                            conn, {"active_scene": "daily", "distraction_grace_sec": 45}
                        )
                        exited_deep_focus_auto = True
                    event_bus.broadcast("focus_update", {"session": None, "reason": "completed"})
                    rpk_sync_alert = "专注阶段已完成！"
                    lvl = "urgent" if active_focus["strictness"] == "strict" else "normal"
                    pending_alerts.append(
                        {
                            "level": lvl,
                            "title": "专注阶段完成！",
                            "message": f"「{active_focus['title']}」已完成 {active_focus['planned_minutes']} 分钟，记得休息与复盘。",
                        }
                    )
                elif int(active_focus["checkin_interval_min"]) > 0:
                    pending_since = active_focus["checkin_pending_since"] or ""
                    if not pending_since and active_focus["next_checkin_at"]:
                        nxt_dt = datetime.datetime.strptime(
                            active_focus["next_checkin_at"], "%Y-%m-%d %H:%M:%S"
                        )
                        if now >= nxt_dt:
                            conn.execute(
                                "UPDATE focus_sessions SET checkin_pending_since = ?, alert_count = alert_count + 1 WHERE id = ?",
                                (now_s, active_focus["id"]),
                            )
                            conn.commit()
                            event_bus.broadcast(
                                "focus_update",
                                {"session": format_focus_session(conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (active_focus["id"],)).fetchone())},
                            )
                            rpk_sync_alert = "⏰ 请点「打卡」确认学习"
                            pending_alerts.append(
                                {
                                    "level": "normal",
                                    "title": "学习监督打卡",
                                    "message": f"正在监督「{active_focus['title']}」，请在 {active_focus['grace_minutes']} 分钟内打卡（手环音乐点播放即可）！",
                                }
                            )
                    elif pending_since:
                        p_dt = datetime.datetime.strptime(pending_since, "%Y-%m-%d %H:%M:%S")
                        grace_sec = max(1, int(active_focus["grace_minutes"])) * 60
                        if (now - p_dt).total_seconds() >= grace_sec:
                            missed = int(active_focus["missed_checkins"]) + 1
                            conn.execute(
                                """
                                UPDATE focus_sessions
                                SET missed_checkins = ?, alert_count = alert_count + 1, checkin_pending_since = ?
                                WHERE id = ?
                                """,
                                (missed, now_s, active_focus["id"]),
                            )
                            conn.commit()
                            event_bus.broadcast(
                                "focus_update",
                                {"session": format_focus_session(conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (active_focus["id"],)).fetchone())},
                            )
                            lvl = (
                                "urgent"
                                if active_focus["strictness"] == "strict" or missed >= 2
                                else "normal"
                            )
                            pending_alerts.append(
                                {
                                    "level": lvl,
                                    "title": "监督报警：走神/超时未打卡",
                                    "message": f"「{active_focus['title']}」已连续 {missed} 次未打卡，请立即回到学习状态！",
                                }
                            )

            task_rows = conn.execute(
                "SELECT * FROM study_tasks WHERE status IN ('pending', 'active') AND deadline != '' AND overdue_alerted = 0"
            ).fetchall()
            for tr in task_rows:
                try:
                    dl_dt = parse_dt(tr["deadline"])
                except ValueError:
                    continue
                if now >= dl_dt:
                    conn.execute(
                        "UPDATE study_tasks SET status = 'overdue', overdue_alerted = 1 WHERE id = ?",
                        (tr["id"],),
                    )
                    conn.commit()
                    lvl = "urgent" if tr["strictness"] == "strict" else "normal"
                    pending_alerts.append(
                        {
                            "level": lvl,
                            "title": "学习任务逾期报警",
                            "message": f"任务「{tr['title']}」已超过截止时间（{tr['deadline']}），请立即处理！",
                        }
                    )

        if exited_deep_focus_auto:
            if band_manager.connected:
                with contextlib.suppress(Exception):
                    await band_manager.run(lambda band: band.set_dnd(False))
            event_bus.broadcast("scene_update", {"scene": "daily", "config": new_cfg_auto, "dnd_enabled": False})
            db.log_action("agent_supervisor", "scene:daily", "ok", "专注完成自动切回日常办公，手环勿扰已关闭")

        for al in pending_alerts:
            try:
                await alert_band(al["title"], al["message"], level=al["level"], source="agent_supervisor")
                event_bus.broadcast("alert_fired", al)
                if rpk_sync_alert is None:
                    rpk_sync_alert = al["title"]
            except Exception as exc:
                db.log_action("agent_supervisor", "alert_send", "error", str(exc))

        if rpk_sync_alert is not None:
            await push_focus_music_hud()
            asyncio.create_task(sync_rpk_state_bg(alert_text=rpk_sync_alert))
    except Exception as exc:
        db.log_action("agent_supervisor", "study_supervision", "error", str(exc))


async def job_music_hud_refresh() -> None:
    if not band_manager.connected or app_state.ble_lock.locked():
        return
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        has_active = conn.execute("SELECT 1 FROM focus_sessions WHERE status = 'active' LIMIT 1").fetchone() is not None
    if has_active and cfg.get("music_hud_enabled", True):
        app_state.last_hud_sync_at = now_dt()
        await push_focus_music_hud()


async def job_band_health_poll() -> None:
    now = now_dt()
    settings = get_settings()
    if (now - app_state.startup_dt).total_seconds() < 30:
        return
    if not settings.band_uuid or not settings.band_auth_key:
        return
    if app_state.ble_lock.locked():
        return
    if app_state.last_poll_attempt_at is not None and (now - app_state.last_poll_attempt_at).total_seconds() < 120:
        return

    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        if not cfg.get("monitor_enabled", True):
            return
        last_snap = conn.execute("SELECT created_at FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
        interval_sec = max(1, int(cfg.get("monitor_interval_min", 15))) * 60
        if last_snap is not None:
            last_dt = datetime.datetime.strptime(last_snap["created_at"], "%Y-%m-%d %H:%M:%S")
            if (now - last_dt).total_seconds() < interval_sec:
                return

    app_state.last_poll_attempt_at = now
    try:
        async def _poll(band: MiBandV2Session) -> tuple[Dict[str, object], Dict[str, object]]:
            bat = await band.get_battery()
            stats = await band.get_realtime_stats(wait_sec=18.0, fast=False)
            return bat, stats

        bat, stats = await band_manager.run(_poll)
        with db.connect() as conn2:
            cfg2 = db.get_monitor_config(conn2)
            snap = save_health_snapshot(conn2, bat, stats)
            if snap is not None:
                db.log_action(
                    "agent_supervisor",
                    "auto_collect",
                    "ok",
                    f"bat={snap.get('battery_percent')}% steps={snap.get('steps')} hr={snap.get('heart_rate_bpm')}",
                )
                event_bus.broadcast("snapshot_saved", snap)
                anomalies = evaluate_snapshot_anomalies(conn2, snap, cfg2)
            else:
                anomalies = []
        for an in anomalies:
            await alert_band(an["title"], an["message"], level=an["level"], source="agent_supervisor")
            event_bus.broadcast("alert_fired", an)
    except Exception as exc:
        db.log_action("agent_supervisor", "auto_collect", "error", str(exc))


async def job_weather_auto_sync() -> None:
    if not band_manager.connected or app_state.ble_lock.locked():
        return
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
    if cfg.get("weather_auto_sync", True):
        with contextlib.suppress(Exception):
            await sync_weather_to_band(source="agent_supervisor")


async def job_health_files_sync() -> None:
    if not band_manager.connected or app_state.ble_lock.locked():
        return
    app_state.last_health_file_sync_at = now_dt()
    try:
        sync_res = await band_manager.run(
            lambda band: band.sync_health_files(include_past=False, max_files=8, keep_on_device=True)
        )
        with db.connect() as conn3:
            saved = save_synced_health_data(conn3, sync_res)
            ov = get_health_overview(conn3, days=7, limit=200)
        event_bus.broadcast("health_synced", {"saved": saved, "overview": ov})
    except Exception:
        pass


def create_scheduler() -> AsyncIOScheduler:
    """Create and configure the APScheduler AsyncIOScheduler with isolated jobs."""
    scheduler = AsyncIOScheduler()
    common_opts = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 30}

    scheduler.add_job(job_routine_scheduler, "interval", seconds=20, id="routine_scheduler", **common_opts)
    scheduler.add_job(job_mac_context_poll, "interval", seconds=10, id="mac_context_poll", **common_opts)
    scheduler.add_job(job_study_supervision, "interval", seconds=10, id="study_supervision", **common_opts)
    scheduler.add_job(job_music_hud_refresh, "interval", seconds=60, id="music_hud_refresh", **common_opts)
    scheduler.add_job(job_band_health_poll, "interval", seconds=60, id="band_health_poll", **common_opts)
    scheduler.add_job(job_weather_auto_sync, "interval", seconds=3600, id="weather_auto_sync", **common_opts)
    scheduler.add_job(job_health_files_sync, "interval", seconds=3600, id="health_files_sync", **common_opts)
    return scheduler
