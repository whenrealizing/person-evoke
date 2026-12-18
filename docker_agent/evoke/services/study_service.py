from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import sqlite3
from typing import Any, Dict, Optional

from evoke.config import RPK_APP_ID
from evoke.services.activity_storage import day_bounds
from evoke.db import db
from evoke.schemas.study import FocusStartReq, FocusStopReq
from evoke.services.band_manager import alert_band, band_manager
from evoke.services.exceptions import DomainNotFoundError
from evoke.services.health_service import get_health_overview
from evoke.state import app_state, event_bus
from evoke.utils import now_dt, now_str


def format_focus_session(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    d = dict(row)
    now = now_dt()
    try:
        ends_dt = datetime.datetime.strptime(d["ends_at"], "%Y-%m-%d %H:%M:%S")
        d["remaining_seconds"] = max(0, int((ends_dt - now).total_seconds()))
    except Exception:
        d["remaining_seconds"] = 0
    try:
        started_dt = datetime.datetime.strptime(d["started_at"], "%Y-%m-%d %H:%M:%S")
        d["elapsed_seconds"] = max(0, int((now - started_dt).total_seconds()))
    except Exception:
        d["elapsed_seconds"] = 0
    d["checkin_pending"] = bool(d.get("checkin_pending_since"))
    if d.get("next_checkin_at"):
        try:
            nxt_dt = datetime.datetime.strptime(d["next_checkin_at"], "%Y-%m-%d %H:%M:%S")
            d["next_checkin_in_seconds"] = max(0, int((nxt_dt - now).total_seconds()))
        except Exception:
            d["next_checkin_in_seconds"] = None
    else:
        d["next_checkin_in_seconds"] = None
    return d


def compute_focus_hud_text(conn: sqlite3.Connection) -> tuple[int, str, str]:
    row = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        cnt = conn.execute(
            "SELECT COUNT(*) FROM study_tasks WHERE status IN ('pending', 'active', 'overdue')"
        ).fetchone()[0]
        return 0, "待机 · 下曲冲刺 · 播刷新", f"待办 {cnt} 项 · 音量+/-切模式"
    fmt = format_focus_session(row)
    assert fmt is not None
    rem_min = max(0, (fmt["remaining_seconds"] + 59) // 60)
    if fmt["checkin_pending"]:
        return 1, f"⏰ 请打卡: {row['title']}", f"剩 {rem_min}m · 点播放确认"
    return 1, f"专注: {row['title']}", f"剩 {rem_min}m · 上曲结束/下曲+5m"


async def push_focus_music_hud(
    state_override: Optional[int] = None,
    track_override: Optional[str] = None,
    artist_override: Optional[str] = None,
    volume_override: int = 50,
) -> None:
    if not band_manager.connected:
        return
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        if not cfg.get("music_hud_enabled", True) and track_override is None:
            return
        st, tr, ar = compute_focus_hud_text(conn)
    if state_override is not None:
        st = state_override
    if track_override is not None:
        tr = track_override
    if artist_override is not None:
        ar = artist_override
    with contextlib.suppress(Exception):
        await band_manager.run(lambda band: band.set_music_info(state=st, track=tr, artist=ar, volume=volume_override))


def build_rpk_state_payload(conn: sqlite3.Connection, alert_text: str = "") -> Dict[str, Any]:
    now = now_dt()
    today_prefix = now.strftime("%Y-%m-%d")
    cfg = db.get_monitor_config(conn)
    active_focus = format_focus_session(
        conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
    )
    snap = conn.execute("SELECT battery_percent FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    act_rows = conn.execute(
        "SELECT category, SUM(duration_sec) AS secs FROM mac_activity_history WHERE created_at >= ? AND created_at < ? GROUP BY category",
        day_bounds(today_prefix),
    ).fetchall()
    cat_sec = {r["category"]: int(r["secs"] or 0) for r in act_rows}
    focus_min = round(cat_sec.get("focus", 0) / 60, 1)
    distract_min = round(cat_sec.get("distraction", 0) / 60, 1)
    tracked_min = focus_min + distract_min
    focus_ratio = round((focus_min / tracked_min) * 100) if tracked_min > 0 else 100

    cached_bat = (app_state.cached_sync_state or {}).get("battery") or {}
    bat = snap["battery_percent"] if (snap and snap["battery_percent"] is not None) else cached_bat.get("level_percent")

    mac = app_state.current_mac_app or {}
    w = app_state.cached_weather or {}
    w_cur = w.get("current") or {}
    w_str = f"{w_cur.get('temp_c')}°C {w_cur.get('condition_text', '')}".strip() if w_cur else ""
    title = (active_focus.get("title") if active_focus else "待机中") or "待机中"
    mac_label = str(mac.get("display_label") or mac.get("app_name") or "--")

    # Determine RPK UI mode & compact micro-step hint
    target_min = max(15, int(cfg.get("core_focus_target_min", 60)))
    done_rows = conn.execute(
        "SELECT planned_minutes FROM focus_sessions WHERE started_at >= ? AND started_at < ? AND status = 'completed' AND COALESCE(session_kind,'focus') != 'rest_15m'",
        day_bounds(today_prefix),
    ).fetchall()
    done_min = sum(int(r["planned_minutes"] or 0) for r in done_rows)
    core_done = done_min >= target_min
    is_resting = app_state.rest_until is not None and app_state.rest_until > now

    if app_state.pending_distraction_prompt:
        rpk_mode = "distract"
    elif active_focus is not None:
        rpk_mode = "focus"
    elif is_resting:
        rpk_mode = "rest"
    elif core_done and bool(cfg.get("auto_free_mode_enabled", True)):
        rpk_mode = "free"
    elif app_state.active_desk_streak_sec >= int(cfg.get("inactivity_nudge_min", 25)) * 60:
        rpk_mode = "nudge"
    else:
        rpk_mode = "idle"

    top_task = conn.execute(
        "SELECT title, first_step_8m FROM study_tasks WHERE status != 'completed' ORDER BY CASE priority_tier WHEN 'core' THEN 0 WHEN 'secondary' THEN 1 ELSE 2 END, id DESC LIMIT 1"
    ).fetchone()
    step_hint = ""
    if top_task:
        step_hint = str(top_task["first_step_8m"] or top_task["title"] or "").strip()

    slp = conn.execute("SELECT total_minutes FROM sleep_sessions ORDER BY wakeup_ts DESC LIMIT 1").fetchone()
    energy_est = 72
    if slp and slp["total_minutes"] is not None:
        sm = int(slp["total_minutes"])
        energy_est = 86 if sm >= 450 else (76 if sm >= 390 else (60 if sm >= 330 else 42))

    out: Dict[str, Any] = {
        "t": title[:16],
        "s": cfg.get("active_scene", "daily"),
        "a": active_focus is not None,
        "r": int(active_focus.get("remaining_seconds", 0)) if active_focus else 0,
        "c": bool(active_focus.get("checkin_pending")) if active_focus else False,
        "m": mac_label[:14],
        "mc": str(mac.get("category") or "neutral"),
        "rt": int(focus_ratio),
        "b": bat if bat is not None else "--",
        "w": w_str[:12],
        "md": rpk_mode,
        "e": energy_est,
        "st": step_hint[:14],
    }
    if alert_text:
        out["msg"] = alert_text[:20]
    return out


async def sync_rpk_state_bg(
    alert_text: str = "",
    app_id: str = RPK_APP_ID,
    launch: bool = True,
    sync_connected: Optional[bool] = None,
) -> None:
    if not band_manager.connected:
        return
    if sync_connected is None:
        sync_connected = bool(launch)
    async with app_state.rpk_sync_lock:
        if not band_manager.connected:
            return
        with db.connect() as conn:
            payload = build_rpk_state_payload(conn, alert_text=alert_text)
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            await band_manager.run(
                lambda band: band.send_rpk_message(
                    app_id, raw, launch=launch, sync_connected=bool(sync_connected)
                )
            )
            db.log_action(
                "agent_rpk",
                "rpk_sync",
                "ok",
                f"{app_id} {len(raw)}B scene={payload.get('s')} active={payload.get('a')}",
            )
        except Exception as exc:
            if "not installed" not in str(exc).lower():
                db.log_action("agent_rpk", "rpk_sync", "error", str(exc))


async def complete_active_checkin(source: str = "band_button") -> Optional[Dict[str, Any]]:
    now = now_dt()
    now_s = now.strftime("%Y-%m-%d %H:%M:%S")
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        interval = int(row["checkin_interval_min"])
        next_s = (now + datetime.timedelta(minutes=interval)).strftime("%Y-%m-%d %H:%M:%S") if interval > 0 else ""
        conn.execute(
            "UPDATE focus_sessions SET last_checkin_at = ?, checkin_pending_since = '', next_checkin_at = ? WHERE id = ?",
            (now_s, next_s, row["id"]),
        )
        updated = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (row["id"],)).fetchone()
    db.log_action(source, "focus_checkin", "ok", f"session={row['id']} title={row['title']}")
    fmt = format_focus_session(updated)
    event_bus.broadcast("focus_update", {"session": fmt, "source": source})
    if source != "band_rpk":
        asyncio.create_task(sync_rpk_state_bg(alert_text=f"已打卡 ✓ {fmt['title']}"))
    return fmt


async def extend_active_focus(minutes: int = 5, source: str = "band_button") -> Optional[Dict[str, Any]]:
    with db.transaction() as conn:
        row = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        ends_dt = datetime.datetime.strptime(row["ends_at"], "%Y-%m-%d %H:%M:%S") + datetime.timedelta(minutes=minutes)
        new_ends = ends_dt.strftime("%Y-%m-%d %H:%M:%S")
        new_planned = int(row["planned_minutes"]) + minutes
        conn.execute(
            "UPDATE focus_sessions SET ends_at = ?, planned_minutes = ? WHERE id = ?",
            (new_ends, new_planned, row["id"]),
        )
        updated = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (row["id"],)).fetchone()
    db.log_action(source, "focus_extend", "ok", f"+{minutes}m session={row['id']}")
    fmt = format_focus_session(updated)
    event_bus.broadcast("focus_update", {"session": fmt, "source": source})
    if source != "band_rpk":
        asyncio.create_task(sync_rpk_state_bg(alert_text=f"已延长 +{minutes}m"))
    return fmt


async def start_study_focus(req: FocusStartReq, push_rpk: bool = True) -> Dict[str, Any]:
    now = now_dt()
    planned = max(1, min(int(req.planned_minutes), 360))
    interval = max(0, min(int(req.checkin_interval_min), 120))
    grace = max(1, min(int(req.grace_minutes), 30))
    strictness = req.strictness if req.strictness in ("gentle", "normal", "strict") else "normal"
    started_s = now.strftime("%Y-%m-%d %H:%M:%S")
    ends_s = (now + datetime.timedelta(minutes=planned)).strftime("%Y-%m-%d %H:%M:%S")
    next_checkin_s = (
        (now + datetime.timedelta(minutes=interval)).strftime("%Y-%m-%d %H:%M:%S") if interval > 0 else ""
    )

    session_kind = req.session_kind if req.session_kind in ("focus", "micro_8m", "recovery", "rest_15m") else "focus"
    app_state.active_desk_streak_sec = 0
    app_state.pending_distraction_prompt = None
    app_state.rest_until = None

    with db.transaction() as conn:
        conn.execute("UPDATE focus_sessions SET status = 'aborted' WHERE status = 'active'")
        if req.task_id is not None:
            conn.execute(
                "UPDATE study_tasks SET status = 'active' WHERE id = ? AND status IN ('pending', 'overdue')",
                (req.task_id,),
            )
        cur = conn.execute(
            """
            INSERT INTO focus_sessions (
                task_id, title, planned_minutes, checkin_interval_min, grace_minutes,
                strictness, status, started_at, ends_at, next_checkin_at,
                session_kind, project_id, deliverable
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            """,
            (
                req.task_id,
                req.title.strip() or "深度专注学习",
                planned,
                interval,
                grace,
                strictness,
                started_s,
                ends_s,
                next_checkin_s,
                session_kind,
                req.project_id,
                (req.deliverable or "").strip(),
            ),
        )
        row = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (cur.lastrowid,)).fetchone()

    notify_err = None
    try:
        await alert_band(
            "开始学习监督",
            f"「{req.title.strip() or '深度专注学习'}」开始，计划 {planned} 分钟"
            + (f"，每 {interval} 分钟打卡一次。" if interval > 0 else "。"),
            level="gentle",
            source="agent_supervisor",
        )
        await push_focus_music_hud()
    except Exception as exc:
        notify_err = str(exc)
        db.log_action("agent_supervisor", "focus_start_notify", "error", notify_err)

    fmt = format_focus_session(row)
    event_bus.broadcast("focus_update", {"session": fmt, "source": "web"})
    event_bus.broadcast("workbench_update", {"reason": "focus_start"})
    if push_rpk:
        asyncio.create_task(sync_rpk_state_bg(alert_text=f"开始专注：{fmt['title']}"))
    return {"ok": True, "session": fmt, "notify_error": notify_err}


async def stop_study_focus(req: FocusStopReq, push_rpk: bool = True) -> Dict[str, Any]:
    final_status = req.status if req.status in ("completed", "aborted") else "completed"
    exited_deep_focus = False
    new_cfg: Optional[Dict[str, Any]] = None
    with db.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            raise DomainNotFoundError("当前没有进行中的专注监督会话")
        conn.execute(
            "UPDATE focus_sessions SET status = ?, checkin_pending_since = '' WHERE id = ?",
            (final_status, row["id"]),
        )
        if req.mark_task_completed and row["task_id"] is not None:
            conn.execute(
                "UPDATE study_tasks SET status = 'completed', completed_at = ? WHERE id = ?",
                (now_str(), row["task_id"]),
            )
        cfg = db.get_monitor_config(conn)
        if cfg.get("active_scene") == "deep_focus":
            new_cfg = db.save_monitor_config(conn, {"active_scene": "daily", "distraction_grace_sec": 45})
            exited_deep_focus = True
        updated = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (row["id"],)).fetchone()

    if exited_deep_focus:
        if band_manager.connected:
            with contextlib.suppress(Exception):
                await band_manager.run(lambda band: band.set_dnd(False))
        event_bus.broadcast("scene_update", {"scene": "daily", "config": new_cfg, "dnd_enabled": False})
        db.log_action("web", "scene:daily", "ok", "退出深度冲刺自动切回日常办公，手环勿扰已关闭")

    db.log_action("web", "focus_stop", "ok", f"session={row['id']} status={final_status}")
    fmt = format_focus_session(updated)
    event_bus.broadcast("focus_update", {"session": None, "source": "web"})
    event_bus.broadcast("workbench_update", {"reason": f"focus_{final_status}"})
    asyncio.create_task(push_focus_music_hud())
    if push_rpk:
        asyncio.create_task(sync_rpk_state_bg(alert_text="专注已结束"))
    return {"ok": True, "session": fmt, "exited_deep_focus": exited_deep_focus}
