from __future__ import annotations

import asyncio
import contextlib
import datetime
from typing import Any, Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from evoke.schemas.ingestion import Apple, HealthFiles, Snapshot, Weather
from evoke.services import ingestion
from evoke.config import get_settings
from evoke.db import db
from evoke.services.storage_maintenance import maintain_storage
from evoke.services.band_manager import alert_band, band_manager
from evoke.services.mac_supervision import supervise_mac
from evoke.services.review_service import evaluate_pending_interventions
from evoke.services.schedule_service import fire_calendar_event, fire_routine, routine_matches_day
from evoke.services.study_service import format_focus_session, push_focus_music_hud, sync_rpk_state_bg
from evoke.state import app_state, event_bus
from evoke.utils import now_dt, parse_dt, parse_hhmm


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
        await supervise_mac()
    except Exception as exc:
        db.log_action("agent_supervisor", "mac_context_poll", "error", type(exc).__name__)


async def job_apple_poll() -> None:
    with db.connect() as conn:
        if not db.get_monitor_config(conn).get("mac_monitor_enabled", True):
            return
    try:
        await ingestion.execute(Apple(), origin="agent_supervisor")
    except Exception as exc:
        db.log_action("agent_supervisor", "apple_shared_sync", "error", type(exc).__name__)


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
                    sess_kind = str(active_focus["session_kind"] if "session_kind" in active_focus.keys() else "focus")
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
                    event_bus.broadcast("workbench_update", {"reason": "focus_completed", "session_kind": sess_kind})
                    if sess_kind == "micro_8m":
                        rpk_sync_alert = "8分钟完成！点继续1小时"
                        event_bus.broadcast("micro_completed", {"title": active_focus["title"]})
                        pending_alerts.append(
                            {
                                "level": "gentle",
                                "title": "8 分钟起步已完成！",
                                "message": f"「{active_focus['title']}」已经动起来了，点击手环或网页可顺势继续完成 1 小时核心专注。",
                            }
                        )
                    else:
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

            # Bedtime - 1h gentle review reminder & periodic 15m intervention effectiveness evaluation
            today_s = now.strftime("%Y-%m-%d")
            bed_str = str(cfg.get("bedtime_target", "23:30"))
            with contextlib.suppress(ValueError):
                bh, bm, _ = parse_hhmm(bed_str)
                cur_m = now.hour * 60 + now.minute
                bed_m = bh * 60 + bm
                win_start = (bed_m - 60) % 1440
                if cur_m >= win_start and cur_m < bed_m and app_state.last_bedtime_nudge_date != today_s:
                    app_state.last_bedtime_nudge_date = today_s
                    event_bus.broadcast("bedtime_review", {"bedtime_target": bed_str, "date": today_s})
                    event_bus.broadcast("workbench_update", {"reason": "bedtime_review"})
                    pending_alerts.append(
                        {
                            "level": "gentle",
                            "title": "睡前 1 小时 · 今日收工复盘",
                            "message": f"距离目标入睡时间 {bed_str} 还有约 1 小时，打开复盘页面或让我帮你总结一下今天吧。",
                        }
                    )

            if app_state.can_fire_rule("eval_interventions", 5):
                evaluate_pending_interventions(conn)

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
        await ingestion.execute(Snapshot(monitor=True), origin="agent_supervisor")
    except Exception as exc:
        db.log_action("agent_supervisor", "auto_collect", "error", str(exc))


async def job_weather_auto_sync() -> None:
    if not band_manager.connected or app_state.ble_lock.locked():
        return
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
    if cfg.get("weather_auto_sync", True):
        with contextlib.suppress(Exception):
            await ingestion.execute(Weather(), origin="agent_supervisor")


async def job_health_files_sync() -> None:
    if not band_manager.connected or app_state.ble_lock.locked():
        return
    app_state.last_health_file_sync_at = now_dt()
    try:
        await ingestion.execute(HealthFiles(include_past=False, max_files=8), origin="agent_supervisor")
    except Exception as exc:
        db.log_action("agent_supervisor", "health_sync", "error", type(exc).__name__)


def create_scheduler() -> AsyncIOScheduler:
    """Create and configure the APScheduler AsyncIOScheduler with isolated jobs."""
    scheduler = AsyncIOScheduler()
    common_opts = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 30}

    scheduler.add_job(maintain_storage, "interval", hours=6, next_run_time=now_dt(), id="storage_maintenance", **common_opts)
    scheduler.add_job(job_routine_scheduler, "interval", seconds=20, id="routine_scheduler", **common_opts)
    scheduler.add_job(job_mac_context_poll, "interval", seconds=10, id="mac_context_poll", **common_opts)
    scheduler.add_job(job_apple_poll, "interval", seconds=300, next_run_time=now_dt() + datetime.timedelta(seconds=20), id="apple_poll", **common_opts)
    scheduler.add_job(job_study_supervision, "interval", seconds=10, id="study_supervision", **common_opts)
    scheduler.add_job(job_music_hud_refresh, "interval", seconds=60, id="music_hud_refresh", **common_opts)
    scheduler.add_job(job_band_health_poll, "interval", seconds=60, id="band_health_poll", **common_opts)
    scheduler.add_job(job_weather_auto_sync, "interval", seconds=3600, id="weather_auto_sync", **common_opts)
    scheduler.add_job(job_health_files_sync, "interval", seconds=3600, id="health_files_sync", **common_opts)
    return scheduler
