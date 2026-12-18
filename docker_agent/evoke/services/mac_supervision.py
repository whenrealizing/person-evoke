"""Apply focus and rest rules to a committed Mac sample."""
import asyncio
import contextlib
import datetime

from evoke.db import db
from evoke.schemas.ingestion import Mac
from evoke.services import ingestion
from evoke.services.band_manager import alert_band
from evoke.services.health_service import get_health_overview
from evoke.services.daily_progress import _today_core_progress, compute_energy_status
from evoke.services.review_service import log_intervention
from evoke.services.study_service import push_focus_music_hud, sync_rpk_state_bg
from evoke.state import app_state, event_bus
from evoke.utils import now_dt


def _reset_streaks() -> None:
    app_state.distraction_streak_sec = 0
    app_state.active_desk_streak_sec = 0
    app_state.continuous_work_sec = 0
    app_state.window_switch_ts.clear()
    app_state.pending_distraction_prompt = None


async def supervise_mac() -> None:
    now = now_dt()
    now_s = now.strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        active_focus = conn.execute(
            "SELECT * FROM focus_sessions WHERE status = 'active' AND ends_at > ? ORDER BY id DESC LIMIT 1", (now_s,)
        ).fetchone()

    last = app_state.last_supervision_at
    app_state.last_supervision_at = None
    interval = (now - last).total_seconds() if last else 0
    contiguous = 0 < interval <= 15
    # A sample covers at most ten seconds, matching record_mac_sample.
    seconds = min(10, round(interval)) if contiguous else 10
    try:
        sample = await ingestion.execute(Mac(), origin="agent_supervisor")
    except Exception:
        _reset_streaks()
        raise
    if not contiguous or not sample["app"]:
        _reset_streaks()
    if not sample["app"]:
        return
    app_state.last_supervision_at = now
    is_idle = sample["app"]["status"] != "active" or not sample["app"]["display_label"]
    cat = sample["app"]["category"]
    display_label = sample["app"]["display_label"]
    today_s = now.strftime("%Y-%m-%d")
    with db.connect() as conn_b:
        core_prog = _today_core_progress(conn_b, today_s, cfg)

    free_mode = bool(core_prog.get("free_mode_active"))
    is_resting = active_focus is not None and active_focus["session_kind"] == "rest_15m"
    if app_state.rest_until is not None:
        if now < app_state.rest_until:
            is_resting = True
        else:
            app_state.rest_until = None
            with contextlib.suppress(Exception):
                await alert_band("15 分钟休息结束", "精力恢复一些了吗？可以回来继续推进下一步。", level="gentle", source="agent_supervisor")
                await sync_rpk_state_bg(alert_text="休息结束，准备继续")
            event_bus.broadcast("workbench_update", {"reason": "rest_ended"})

    pending = app_state.pending_distraction_prompt
    if pending and (cat != "distraction" or pending.get("app_or_domain") != display_label or free_mode):
        app_state.pending_distraction_prompt = None
    if is_idle or is_resting:
        _reset_streaks()
    elif free_mode:
        # Core focus goal achieved -> disable distraction alerts; watch for overwork (>90m or stress/HR spike)
        app_state.distraction_streak_sec = 0
        app_state.active_desk_streak_sec = 0
        if cat == "focus":
            app_state.continuous_work_sec += seconds
            overwork_sec = max(30, int(cfg.get("overwork_alert_min", 90))) * 60
            phys_strained = False
            if 3600 <= app_state.continuous_work_sec < overwork_sec:
                with db.connect() as conn_h:
                    latest = get_health_overview(conn_h, days=1, limit=20).get("latest") or {}
                for field, timestamp, threshold in (("heart_rate_bpm", "heart_rate_at", 95),
                                                    ("stress_score", "stress_at", 70)):
                    try:
                        age = (now - datetime.datetime.fromisoformat(latest[timestamp])).total_seconds()
                    except (KeyError, TypeError, ValueError):
                        continue
                    if 0 <= age <= 900 and (latest.get(field) or 0) >= threshold:
                        phys_strained = True
            if (app_state.continuous_work_sec >= overwork_sec or phys_strained) and app_state.can_fire_rule("overwork_rest", 45):
                with db.transaction() as conn_i:
                    energy = compute_energy_status(conn_i, today_s)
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
        app_state.continuous_work_sec = 0
        if active_focus is None and cat == "distraction":
            app_state.active_desk_streak_sec += seconds
            nudge_sec = max(5, int(cfg.get("inactivity_nudge_min", 25))) * 60
            if app_state.active_desk_streak_sec >= nudge_sec and app_state.can_fire_rule("micro_nudge", 60):
                app_state.last_micro_nudge_date = today_s
                with db.transaction() as conn_i:
                    energy = compute_energy_status(conn_i, today_s)
                    log_intervention(
                        conn_i,
                        trigger_type="inactivity_25m",
                        strategy="micro_8m",
                        message="分心类应用连续使用达到提醒时长，推送 8 分钟起步",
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
            if sample["changed"]:
                app_state.distraction_streak_sec = 0
            app_state.distraction_streak_sec += seconds
            grace_sec = max(10, int(cfg.get("distraction_grace_sec", 30)))
            cd_min = max(2, int(cfg.get("alert_cooldown_min", 15)) // 3)
            if app_state.distraction_streak_sec >= grace_sec and app_state.can_fire_rule("mac_distraction", cd_min):
                with db.transaction() as conn_i:
                    energy = compute_energy_status(conn_i, today_s)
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

    if sample["changed"] or sample["title_changed"] or app_state.last_sse_app_push is None or (now - app_state.last_sse_app_push).total_seconds() >= 30:
        app_state.last_sse_app_push = now
        event_bus.broadcast(
            "activity_update",
            {**app_state.current_mac_app, "distraction_streak_sec": app_state.distraction_streak_sec},
        )
