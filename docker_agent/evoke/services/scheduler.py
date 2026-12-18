from __future__ import annotations

import asyncio
import contextlib
import datetime
from typing import Dict, List, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from evoke.bridge_client import BridgeClient
from evoke.config import get_settings
from evoke.db import db
from evoke.services.activity_storage import record_mac_sample
from evoke.services.storage_maintenance import maintain_storage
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
from evoke.services.review_service import (
    _today_core_progress,
    compute_energy_status,
    evaluate_pending_interventions,
    log_intervention,
)
from evoke.services.schedule_service import fire_calendar_event, fire_routine, routine_matches_day
from evoke.services.study_service import format_focus_session, push_focus_music_hud, sync_rpk_state_bg
from evoke.services.weather_service import sync_weather_to_band
from evoke.state import app_state, event_bus
from evoke.utils import normalize_mac, now_dt, parse_dt, parse_hhmm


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
            app_state.current_mac_app = {}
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
        if cat == "distraction" and app_state.is_temp_whitelisted(f"{app_name} {tab_url} {display_label}"):
            cat = "focus"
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
                record_mac_sample(
                    conn_a, now, "screen_lock" if screen_locked else "idle",
                    "锁屏" if screen_locked else "电脑空闲", "", "idle", location_label,
                    f"idle={round(idle_sec)}s", {"idle_sec": idle_sec, "screen_locked": screen_locked},
                )
            elif display_label:
                record_mac_sample(
                    conn_a, now, "app_usage", display_label, bundle_id, cat, location_label,
                    (tab_title or tab_url)[:240], {"tab_title": tab_title, "tab_url": tab_url} if tab_url or tab_title else {},
                )

        changed = (
            display_label != app_state.current_mac_app.get("display_label")
            or cat != app_state.current_mac_app.get("category")
            or mac_status != app_state.current_mac_app.get("status")
        )
        if changed and not is_idle:
            app_state.record_window_switch()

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

        today_s = now.strftime("%Y-%m-%d")
        with db.connect() as conn_b:
            core_prog = _today_core_progress(conn_b, today_s, cfg)
            energy = compute_energy_status(conn_b, today_s)
            latest_h = get_health_overview(conn_b, days=1, limit=20).get("latest") or {}

        free_mode = bool(core_prog.get("free_mode_active"))
        is_resting = False
        if app_state.rest_until is not None:
            if now < app_state.rest_until:
                is_resting = True
            else:
                app_state.rest_until = None
                with contextlib.suppress(Exception):
                    await alert_band("15 分钟休息结束", "精力恢复一些了吗？可以回来继续推进下一步。", level="gentle", source="agent_supervisor")
                    await sync_rpk_state_bg(alert_text="休息结束，准备继续")
                event_bus.broadcast("workbench_update", {"reason": "rest_ended"})

        if is_idle:
            app_state.distraction_streak_sec = 0
            app_state.active_desk_streak_sec = 0
            app_state.continuous_work_sec = 0
        elif is_resting:
            app_state.distraction_streak_sec = 0
        elif free_mode:
            # Core focus goal achieved -> disable distraction alerts; watch for overwork (>90m or stress/HR spike)
            app_state.distraction_streak_sec = 0
            app_state.active_desk_streak_sec = 0
            if cat == "focus" or active_focus is not None:
                app_state.continuous_work_sec += 10
                overwork_sec = max(30, int(cfg.get("overwork_alert_min", 90))) * 60
                hr_val = latest_h.get("heart_rate_bpm") or 0
                stress_val = latest_h.get("stress_score") or 0
                phys_strained = (app_state.continuous_work_sec >= 3600) and (hr_val >= 95 or stress_val >= 70)
                if (app_state.continuous_work_sec >= overwork_sec or phys_strained) and app_state.can_fire_rule("overwork_rest", 45):
                    with db.transaction() as conn_i:
                        log_intervention(
                            conn_i,
                            trigger_type="overwork",
                            strategy="rest_stretch",
                            message="连续工作过久且体征负荷升高，提醒起身休息",
                            energy_score=energy["energy_score"],
                            energy_level=energy["energy_level"],
                        )
                    with contextlib.suppress(Exception):
                        await alert_band(
                            "起身活动提醒",
                            "你已经连续专注很长时间了，喝口水、远眺拉伸 5 分钟再继续。",
                            level="gentle",
                            source="agent_supervisor",
                        )
                        event_bus.broadcast("alert_fired", {"title": "起身活动提醒", "level": "gentle"})
            else:
                app_state.continuous_work_sec = 0
        else:
            # Pre-core-completion: inactivity 8m micro-start nudge & 3-choice distraction prompt
            if active_focus is None:
                app_state.active_desk_streak_sec += 10
                nudge_sec = max(5, int(cfg.get("inactivity_nudge_min", 25))) * 60
                if app_state.active_desk_streak_sec >= nudge_sec and app_state.can_fire_rule("micro_nudge", 60):
                    app_state.last_micro_nudge_date = today_s
                    with db.transaction() as conn_i:
                        log_intervention(
                            conn_i,
                            trigger_type="inactivity_25m",
                            strategy="micro_8m",
                            message="坐在电脑前超过 25 分钟未启动专注，推送 8 分钟起步",
                            energy_score=energy["energy_score"],
                            energy_level=energy["energy_level"],
                        )
                    event_bus.broadcast("micro_nudge", {"streak_sec": app_state.active_desk_streak_sec})
                    event_bus.broadcast("workbench_update", {"reason": "micro_nudge"})
                    with contextlib.suppress(Exception):
                        await alert_band(
                            "先动起来 · 8 分钟起步",
                            "在电脑前停留一段时间了，不用一口气做完，点手环或网页「先做 8 分钟」吧！",
                            level="gentle",
                            source="agent_supervisor",
                        )
                        asyncio.create_task(sync_rpk_state_bg(alert_text="先做 8 分钟起步", launch=False))
            else:
                app_state.active_desk_streak_sec = 0

            rapid_switching = app_state.window_switches_last_10m() >= 8
            if cat == "distraction" and (active_focus is not None or rapid_switching):
                app_state.distraction_streak_sec += 10
                grace_sec = max(10, int(cfg.get("distraction_grace_sec", 30)))
                cd_min = max(2, int(cfg.get("alert_cooldown_min", 15)) // 3)
                if app_state.distraction_streak_sec >= grace_sec and app_state.can_fire_rule("mac_distraction", cd_min):
                    with db.transaction() as conn_i:
                        iid = log_intervention(
                            conn_i,
                            trigger_type="distraction",
                            strategy="three_choice_prompt",
                            message=f"{display_label} ({app_state.distraction_streak_sec}s)",
                            energy_score=energy["energy_score"],
                            energy_level=energy["energy_level"],
                            meta={"app_or_domain": display_label},
                        )
                    prompt_obj = {
                        "intervention_id": iid,
                        "app_or_domain": display_label,
                        "streak_sec": app_state.distraction_streak_sec,
                        "at": now_s,
                    }
                    app_state.pending_distraction_prompt = prompt_obj
                    alert_obj = {
                        "level": "urgent" if (active_focus and active_focus["strictness"] == "strict") else "normal",
                        "title": "当前为什么停下来？",
                        "message": f"在 {display_label} 停留了 {app_state.distraction_streak_sec}s：可选 [任务卡住] / [累了休息] / [查资料]",
                    }
                    try:
                        await alert_band(alert_obj["title"], alert_obj["message"], level=alert_obj["level"], source="agent_supervisor")
                        event_bus.broadcast("alert_fired", alert_obj)
                        event_bus.broadcast("distraction_prompt", prompt_obj)
                        event_bus.broadcast("workbench_update", {"reason": "distraction_prompt"})
                        await push_focus_music_hud()
                        asyncio.create_task(sync_rpk_state_bg(alert_text="当前为何停下来?"))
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
        if (saved or {}).get("sleep_sessions_saved", 0) > 0:
            event_bus.broadcast("workbench_update", {"reason": "wakeup_sleep_synced"})
    except Exception:
        pass


def create_scheduler() -> AsyncIOScheduler:
    """Create and configure the APScheduler AsyncIOScheduler with isolated jobs."""
    scheduler = AsyncIOScheduler()
    common_opts = {"max_instances": 1, "coalesce": True, "misfire_grace_time": 30}

    scheduler.add_job(maintain_storage, "interval", hours=6, next_run_time=now_dt(), id="storage_maintenance", **common_opts)
    scheduler.add_job(job_routine_scheduler, "interval", seconds=20, id="routine_scheduler", **common_opts)
    scheduler.add_job(job_mac_context_poll, "interval", seconds=10, id="mac_context_poll", **common_opts)
    scheduler.add_job(job_study_supervision, "interval", seconds=10, id="study_supervision", **common_opts)
    scheduler.add_job(job_music_hud_refresh, "interval", seconds=60, id="music_hud_refresh", **common_opts)
    scheduler.add_job(job_band_health_poll, "interval", seconds=60, id="band_health_poll", **common_opts)
    scheduler.add_job(job_weather_auto_sync, "interval", seconds=3600, id="weather_auto_sync", **common_opts)
    scheduler.add_job(job_health_files_sync, "interval", seconds=3600, id="health_files_sync", **common_opts)
    return scheduler
