from __future__ import annotations

import datetime
import json
import sqlite3
from typing import Any, Dict, List, Optional

from evoke.db import db
from evoke.schemas.goals import GoalReq
from evoke.schemas.reviews import (
    ApplyPlanReq,
    DailyReviewSaveReq,
    NoteReq,
)
from evoke.services.daily_progress import _focus_minutes_for_date, _today_core_progress, compute_energy_status
from evoke.services.focus_experiments import experiment_report
from evoke.services.focus_patterns import analyze_day, best_hours
from evoke.services.focus_stats import activity_details, activity_spans, sleep_windows, summarize
from evoke.services.screen_activity import screen_activities, task_activity
from evoke.services.exceptions import DomainNotFoundError, DomainValidationError
from evoke.services.goal_service import create_goal, get_output_balance_status, list_goals
from evoke.services.health_service import get_daily_rhythm_correlation, get_health_overview, get_workout_overview
from evoke.services.study_service import format_focus_session, sync_rpk_state_bg
from evoke.state import app_state, event_bus
from evoke.utils import now_dt, now_str, parse_hhmm


def _collect_day_screen_buckets(
    conn: sqlite3.Connection,
    date_str: str,
    cfg: Dict[str, Any],
    patterns=None,
) -> Dict[str, Any]:
    start = datetime.datetime.fromisoformat(date_str)
    spans, devices, source = activity_spans(conn, start, start + datetime.timedelta(days=1), cfg)
    if patterns is not None:
        patterns[date_str] = analyze_day(spans)
    return {
        **summarize(spans),
        **({"activities": activity_details(spans)} if patterns is not None else {}),
        "source": source,
        "device_minutes": devices,
        "screen_activities": screen_activities(conn, date_str),
    }


def list_notes(conn: sqlite3.Connection, limit: int = 40, tag: str = "") -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM notes ORDER BY pinned DESC, id DESC LIMIT ?",
        (max(1, min(int(limit), 200)),),
    ).fetchall()
    out: List[Dict[str, Any]] = []
    t_filter = (tag or "").strip().lower()
    for r in rows:
        item = dict(r)
        try:
            item["tags"] = json.loads(item.pop("tags_json", "[]") or "[]")
        except Exception:
            item["tags"] = []
        if t_filter and not any(t_filter in str(t).lower() for t in item["tags"]):
            continue
        out.append(item)
    return out


def create_note(conn: sqlite3.Connection, req: NoteReq) -> Dict[str, Any]:
    title = (req.title or "").strip()
    if not title:
        raise DomainValidationError("笔记标题不能为空")
    now_s = now_str()
    src = req.source if req.source in ("manual", "review", "external_ai") else "manual"
    cur = conn.execute(
        """
        INSERT INTO notes (title, content, tags_json, source, review_date, pinned, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            title,
            (req.content or "").strip(),
            json.dumps([str(t).strip() for t in req.tags if str(t).strip()], ensure_ascii=False),
            src,
            (req.review_date or "").strip(),
            1 if req.pinned else 0,
            now_s,
            now_s,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM notes WHERE id = ?", (cur.lastrowid,)).fetchone()
    d = dict(row)
    d["tags"] = json.loads(d.pop("tags_json", "[]") or "[]")
    return d


def update_note(conn: sqlite3.Connection, note_id: int, req: NoteReq) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    if row is None:
        raise DomainNotFoundError("笔记不存在")
    title = (req.title or "").strip() or row["title"]
    src = req.source if req.source in ("manual", "review", "external_ai") else row["source"]
    conn.execute(
        """
        UPDATE notes
        SET title = ?, content = ?, tags_json = ?, source = ?, review_date = ?, pinned = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            title,
            (req.content or "").strip(),
            json.dumps([str(t).strip() for t in req.tags if str(t).strip()], ensure_ascii=False),
            src,
            (req.review_date or "").strip(),
            1 if req.pinned else 0,
            now_str(),
            note_id,
        ),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    d = dict(updated)
    d["tags"] = json.loads(d.pop("tags_json", "[]") or "[]")
    return d


def delete_note(conn: sqlite3.Connection, note_id: int) -> None:
    conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
    conn.commit()


def convert_note_to_project(conn: sqlite3.Connection, note_id: int, kind: str = "monthly") -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
    if row is None:
        raise DomainNotFoundError("笔记不存在")
    proj = create_goal(
        conn,
        GoalReq(
            kind=kind if kind in ("yearly", "monthly", "experiment_30m") else "monthly",
            title=str(row["title"]),
            description=str(row["content"] or ""),
            status="active",
        ),
    )
    conn.execute("UPDATE notes SET converted_project_id = ?, updated_at = ? WHERE id = ?", (proj["id"], now_str(), note_id))
    conn.commit()
    return {"ok": True, "note_id": note_id, "project": proj}


def log_intervention(
    conn: sqlite3.Connection,
    trigger_type: str,
    strategy: str,
    message: str = "",
    energy_score: Optional[int] = None,
    energy_level: str = "normal",
    user_choice: str = "",
    meta: Optional[Dict[str, Any]] = None,
) -> int:
    now_s = now_str()
    cur = conn.execute(
        """
        INSERT INTO intervention_logs (
            created_at, trigger_type, strategy, message, energy_score, energy_level,
            user_choice, choice_at, meta_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            now_s,
            trigger_type,
            strategy,
            message[:300],
            energy_score,
            energy_level,
            user_choice,
            now_s if user_choice else "",
            json.dumps(meta or {}, ensure_ascii=False),
        ),
    )
    conn.commit()
    return int(cur.lastrowid)


def evaluate_pending_interventions(conn: sqlite3.Connection) -> int:
    """Evaluate reminders >= 15 min old: did user enter focus within 15 min?"""
    now = now_dt()
    cutoff_s = (now - datetime.timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
    rows = conn.execute(
        "SELECT id, created_at FROM intervention_logs WHERE effective_focus IS NULL AND created_at <= ? ORDER BY id DESC LIMIT 40",
        (cutoff_s,),
    ).fetchall()
    evaluated = 0
    for r in rows:
        t0_s = str(r["created_at"])
        try:
            t0 = datetime.datetime.strptime(t0_s, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        t1_s = (t0 + datetime.timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        has_session = conn.execute(
            "SELECT 1 FROM focus_sessions WHERE started_at >= ? AND started_at <= ? AND COALESCE(session_kind,'focus') != 'rest_15m' LIMIT 1",
            (t0_s, t1_s),
        ).fetchone() is not None
        focus_secs_row = conn.execute(
            "SELECT SUM(duration_sec) AS secs FROM telemetry_events WHERE started_at >= ? AND started_at <= ? AND category = 'focus'",
            (t0_s, t1_s),
        ).fetchone()
        focus_secs = int((focus_secs_row["secs"] if focus_secs_row else 0) or 0)
        if focus_secs == 0:
            aa_row = conn.execute(
                "SELECT SUM(duration_sec) AS secs FROM app_activity WHERE created_at >= ? AND created_at <= ? AND category = 'focus'",
                (t0_s, t1_s),
            ).fetchone()
            focus_secs = int((aa_row["secs"] if aa_row else 0) or 0)
        eff = 1 if (has_session or focus_secs >= 300) else 0
        conn.execute(
            "UPDATE intervention_logs SET effective_focus = ?, evaluated_at = ? WHERE id = ?",
            (eff, now_str(), r["id"]),
        )
        evaluated += 1
    if evaluated:
        conn.commit()
    return evaluated


def get_intervention_stats(conn: sqlite3.Connection, days: int = 30) -> Dict[str, Any]:
    cutoff = (now_dt() - datetime.timedelta(days=max(1, int(days)))).strftime("%Y-%m-%d %H:%M:%S")
    rows = conn.execute(
        """
        SELECT strategy, energy_level,
               COUNT(*) AS total,
               SUM(CASE WHEN effective_focus IS NOT NULL THEN 1 ELSE 0 END) AS evaluated,
               SUM(CASE WHEN effective_focus = 1 THEN 1 ELSE 0 END) AS succeeded
        FROM intervention_logs
        WHERE created_at >= ?
        GROUP BY strategy, energy_level
        ORDER BY total DESC
        """,
        (cutoff,),
    ).fetchall()
    choice_rows = conn.execute(
        """
        SELECT user_choice, COUNT(*) AS cnt
        FROM intervention_logs
        WHERE created_at >= ? AND user_choice != ''
        GROUP BY user_choice
        """,
        (cutoff,),
    ).fetchall()

    by_strategy: List[Dict[str, Any]] = []
    agg_strat: Dict[str, Dict[str, int]] = {}
    for r in rows:
        st = str(r["strategy"])
        ev = int(r["evaluated"] or 0)
        ok = int(r["succeeded"] or 0)
        tot = int(r["total"] or 0)
        rate = round((ok / ev) * 100) if ev > 0 else None
        by_strategy.append(
            {
                "strategy": st,
                "energy_level": str(r["energy_level"]),
                "total": tot,
                "evaluated": ev,
                "succeeded": ok,
                "success_rate_pct": rate,
            }
        )
        cur = agg_strat.setdefault(st, {"total": 0, "evaluated": 0, "succeeded": 0})
        cur["total"] += tot
        cur["evaluated"] += ev
        cur["succeeded"] += ok

    summary: List[Dict[str, Any]] = []
    for st, vals in agg_strat.items():
        rate = round((vals["succeeded"] / vals["evaluated"]) * 100) if vals["evaluated"] > 0 else None
        summary.append({"strategy": st, **vals, "success_rate_pct": rate})
    summary.sort(key=lambda x: (x["success_rate_pct"] if x["success_rate_pct"] is not None else -1, x["total"]), reverse=True)

    return {
        "days": int(days),
        "summary": summary,
        "by_strategy_energy": by_strategy,
        "choice_counts": {str(r["user_choice"]): int(r["cnt"] or 0) for r in choice_rows},
        "best_strategy": summary[0]["strategy"] if summary and summary[0]["evaluated"] > 0 else None,
    }


def _format_review_row(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    d = dict(row)
    for k_json, k_out in (("suggestions_json", "suggestions"), ("qa_json", "qa")):
        try:
            d[k_out] = json.loads(d.pop(k_json, "[]") or "[]")
        except Exception:
            d[k_out] = []
    return d


def save_daily_review(conn: sqlite3.Connection, date_str: str, req: DailyReviewSaveReq) -> Dict[str, Any]:
    target = (date_str or now_dt().strftime("%Y-%m-%d"))[:10]
    cfg = db.get_monitor_config(conn)
    energy = compute_energy_status(conn, target)
    core_prog = _today_core_progress(conn, target, cfg)
    existing = conn.execute("SELECT created_at FROM daily_reviews WHERE review_date = ?", (target,)).fetchone()
    now_s = now_str()
    created_s = str(existing["created_at"]) if existing else now_s
    day_mode = req.day_mode if req.day_mode in ("normal", "recovery") else energy["recommended_mode"]
    src = req.source if req.source in ("manual", "ai_mcp") else "manual"

    conn.execute(
        """
        INSERT OR REPLACE INTO daily_reviews (
            review_date, energy_score, energy_level, day_mode, wakeup_at, sleep_minutes,
            core_focus_minutes, summary_md, health_analysis, learning_analysis, output_analysis,
            suggestions_json, qa_json, next_first_step, next_core_task, source, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            target,
            energy["energy_score"],
            energy["energy_level"],
            day_mode,
            energy["wakeup_at"],
            energy["sleep_minutes"],
            core_prog["done_minutes"],
            (req.summary_md or "").strip(),
            (req.health_analysis or "").strip(),
            (req.learning_analysis or "").strip(),
            (req.output_analysis or "").strip(),
            json.dumps([str(x) for x in req.suggestions], ensure_ascii=False),
            json.dumps(req.qa, ensure_ascii=False),
            (req.next_first_step or "").strip(),
            (req.next_core_task or "").strip(),
            src,
            created_s,
            now_s,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM daily_reviews WHERE review_date = ?", (target,)).fetchone()
    out = _format_review_row(row)
    assert out is not None
    event_bus.broadcast("review_updated", {"review_date": target, "source": src})
    return out


def list_daily_reviews(conn: sqlite3.Connection, limit: int = 30) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM daily_reviews ORDER BY review_date DESC LIMIT ?",
        (max(1, min(int(limit), 120)),),
    ).fetchall()
    return [r for r in (_format_review_row(row) for row in rows) if r is not None]


def get_daily_review(conn: sqlite3.Connection, date_str: str) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM daily_reviews WHERE review_date = ?", (date_str[:10],)).fetchone()
    return _format_review_row(row)


# Explicit reschedules override the original timestamp. Undated tasks remain available.
TASK_DAY_SQL = """COALESCE(NULLIF(st.scheduled_date, ''), NULLIF(substr(st.scheduled_time, 1, 10), ''),
                           NULLIF(substr(st.deadline, 1, 10), ''), ?) = ?"""


def _fetch_priority_tasks(conn: sqlite3.Connection, date_str: str) -> List[Dict[str, Any]]:
    current = now_str()[:16]
    rows = conn.execute(
        f"""
        SELECT st.*, gp.title AS project_title, gp.kind AS project_kind
        FROM study_tasks st
        LEFT JOIN goals_projects gp ON gp.id = st.project_id
        WHERE st.status != 'completed'
          AND {TASK_DAY_SQL}
        ORDER BY
            CASE st.priority_tier WHEN 'core' THEN 0 WHEN 'secondary' THEN 1 ELSE 2 END,
            CASE st.status WHEN 'active' THEN 0 WHEN 'overdue' THEN 1 ELSE 2 END,
            CASE WHEN st.scheduled_time = '' AND st.deadline = '' AND st.scheduled_date = '' THEN 4
                 WHEN st.scheduled_time = '' THEN 2
                 WHEN st.deadline != '' AND st.deadline < ? THEN 3
                 WHEN st.scheduled_time <= ? THEN 0 ELSE 1 END,
            st.scheduled_time, st.id DESC
        """,
        (date_str, date_str, current, current),
    ).fetchall()
    return [dict(r) for r in rows]


def _default_micro_step(conn: sqlite3.Connection, date_str: str, tasks: List[Dict[str, Any]]) -> str:
    if tasks:
        first_t = tasks[0]
        step = str(first_t.get("first_step_8m") or "").strip()
        if step:
            return step
        return "先用 8 分钟完成一个小步骤，结束后再决定是否继续。"
    prev_d = (datetime.datetime.strptime(date_str, "%Y-%m-%d").date() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    prev_rev = conn.execute("SELECT next_first_step FROM daily_reviews WHERE review_date = ?", (prev_d,)).fetchone()
    if prev_rev and str(prev_rev["next_first_step"] or "").strip():
        return str(prev_rev["next_first_step"]).strip()
    return "先花 8 分钟写下今天最想产出的 1 个小结果与第一步提纲"


def compute_workbench_state(conn: sqlite3.Connection, date_str: Optional[str] = None) -> Dict[str, Any]:
    now = now_dt()
    target = (date_str or now.strftime("%Y-%m-%d"))[:10]
    cfg = db.get_monitor_config(conn)

    energy = compute_energy_status(conn, target)
    core_prog = _today_core_progress(conn, target, cfg)
    goals = list_goals(conn, status="active")
    north_star = next((g for g in goals if g["kind"] == "long_term"), None)
    output_bal = get_output_balance_status(conn, target, gap_days=int(cfg.get("public_release_gap_days", 5)))
    all_tasks = _fetch_priority_tasks(conn, target)

    if energy["recommended_mode"] == "recovery":
        rec_tasks = [t for t in all_tasks if t.get("is_recovery")]
        top_tasks = (rec_tasks or all_tasks)[:1]
    else:
        top_tasks = all_tasks[:3]

    activities = screen_activities(conn, target)
    for task in top_tasks:
        task["activity_kind"] = task_activity(task)

    active_row = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
    active_focus = format_focus_session(active_row)

    rest_rem_sec = active_focus["remaining_seconds"] if active_focus and active_focus.get("session_kind") == "rest_15m" else 0
    if app_state.rest_until is not None and app_state.rest_until > now:
        rest_rem_sec = int((app_state.rest_until - now).total_seconds())

    bedtime_str = str(cfg.get("bedtime_target", "23:30"))
    is_evening = False
    try:
        bh, bm, _ = parse_hhmm(bedtime_str)
        cur_m = now.hour * 60 + now.minute
        bed_m = bh * 60 + bm
        if cur_m >= max(0, bed_m - 60) or cur_m < 240:
            is_evening = True
    except ValueError:
        pass

    if active_focus is not None:
        wb_state = "focusing"
        sub_mode = str(active_focus.get("session_kind") or "focus")
    elif energy["recommended_mode"] == "recovery" and not core_prog["core_completed"]:
        wb_state = "recovery"
        sub_mode = "low_energy"
    elif core_prog["core_completed"] or is_evening:
        wb_state = "free_or_evening"
        sub_mode = "evening_review" if is_evening else "free_time"
    else:
        wb_state = "ready"
        sub_mode = "nudge_8m" if app_state.active_desk_streak_sec >= int(cfg.get("inactivity_nudge_min", 25)) * 60 else "waiting"

    latest_rev = get_daily_review(conn, target) or (list_daily_reviews(conn, limit=1)[0] if list_daily_reviews(conn, limit=1) else None)
    snap = conn.execute("SELECT battery_percent, charging, steps, heart_rate_bpm FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    cached_bat = (app_state.cached_sync_state or {}).get("battery") or {}
    cached_stats = (app_state.cached_sync_state or {}).get("stats") or {}

    return {
        "date": target,
        "workbench_state": wb_state,
        "sub_mode": sub_mode,
        "energy": energy,
        "core_progress": core_prog,
        "north_star": north_star,
        "top_tasks": top_tasks,
        "screen_activities": activities,
        "all_pending_count": len(all_tasks),
        "suggested_micro_step": _default_micro_step(conn, target, top_tasks),
        "active_focus": active_focus,
        "rest_remaining_sec": rest_rem_sec,
        "pending_distraction_prompt": app_state.pending_distraction_prompt,
        "output_balance": output_bal,
        "latest_review": latest_rev,
        "temp_whitelist": app_state.list_temp_whitelist(),
        "bedtime_target": bedtime_str,
        "device_summary": {
            "mac_app": app_state.current_mac_app.get("display_label") or app_state.current_mac_app.get("app_name") or "--",
            "mac_cat": app_state.current_mac_app.get("category") or "neutral",
            "battery_percent": snap["battery_percent"] if (snap and snap["battery_percent"] is not None) else cached_bat.get("level_percent"),
            "steps": snap["steps"] if (snap and snap["steps"] is not None) else cached_stats.get("steps"),
            "heart_rate_bpm": snap["heart_rate_bpm"] if (snap and snap["heart_rate_bpm"] is not None) else cached_stats.get("heart_rate_bpm"),
        },
    }


def _daily_series(conn, target, d_count, cfg, today_screen, patterns=None):
    # Sleep vs Focus paired series over last d_count days
    target_d = datetime.datetime.strptime(target, "%Y-%m-%d").date()
    sleep_by_date: Dict[str, Dict[str, Any]] = {}
    first_day = target_d - datetime.timedelta(days=d_count - 1)
    sleep_rows = conn.execute(
        """SELECT wakeup_at, total_minutes, deep_minutes, sleep_quality FROM sleep_sessions
           WHERE wakeup_at >= ? AND wakeup_at < ? ORDER BY total_minutes DESC, wakeup_ts DESC""",
        (str(first_day), str(target_d + datetime.timedelta(days=1))),
    )
    for row in sleep_rows:
        sleep_by_date.setdefault(row["wakeup_at"][:10], dict(row))

    workout_ov = get_workout_overview(conn, days=d_count, end_date=target_d)
    workout_by_date = {x["date"]: x for x in workout_ov.get("daily_series") or []}

    sleep_focus_series: List[Dict[str, Any]] = []
    for i in range(d_count - 1, -1, -1):
        d_s = (target_d - datetime.timedelta(days=i)).strftime("%Y-%m-%d")
        scr = today_screen if d_s == target else _collect_day_screen_buckets(conn, d_s, cfg, patterns)
        slp = sleep_by_date.get(d_s)
        f_min = _focus_minutes_for_date(conn, d_s)
        wk = workout_by_date.get(d_s, {})
        sleep_focus_series.append(
            {
                "date": d_s,
                "sleep_minutes": int(slp["total_minutes"]) if slp and slp.get("total_minutes") is not None else None,
                "deep_minutes": int(slp["deep_minutes"]) if slp and slp.get("deep_minutes") is not None else None,
                "sleep_quality": slp.get("sleep_quality") if slp else None,
                "wakeup_at": slp.get("wakeup_at") if slp else "",
                "core_focus_minutes": f_min,
                "steps_recorded": wk.get("steps_recorded", False),
                "screen_minutes": scr["screen_minutes"],
                "build_minutes": scr["build_minutes"],
                "study_minutes": scr["study_minutes"],
                "activity_seconds": {a["kind"]: a["seconds"] for a in scr["screen_activities"]},
                "distraction_minutes": scr["distraction_minutes"],
                "foreground_share_percent": scr["foreground_share_percent"],
                "focus_ratio_percent": scr["focus_ratio_percent"],
                "steps": int(wk.get("steps") or 0),
                "calories": int(wk.get("calories") or 0),
                "workout_minutes": int(wk.get("workout_minutes") or 0),
            }
        )

    return sleep_focus_series, workout_ov


def insights_overview(conn, date, days):
    target = str(date or now_dt().date())
    cfg = db.get_monitor_config(conn)
    energy = compute_energy_status(conn, target)
    patterns = {}
    screen = _collect_day_screen_buckets(conn, target, cfg, patterns)
    series, _ = _daily_series(conn, target, days, cfg, screen, patterns)
    for row in series:
        row["longest_seconds"] = patterns[row["date"]]["longest_seconds"]
    return {
        "patterns": patterns[target], "best_hours": best_hours(patterns, now_dt()),
        "experiments": experiment_report(conn, cfg) if target == str(now_dt().date()) else {},
        "date": target, "generated_at": now_str(), "series": series, "screen": screen,
        "bed_at": energy["bed_at"], "wakeup_at": energy["wakeup_at"],
        "windows": sleep_windows(conn, energy, cfg),
        "hours": get_daily_rhythm_correlation(conn, target)["hours"],
    }


def build_review_bundle(conn: sqlite3.Connection, date_str: Optional[str] = None, days: int = 7) -> Dict[str, Any]:
    now = now_dt()
    target = (date_str or now.strftime("%Y-%m-%d"))[:10]
    d_count = max(1, min(int(days), 30))
    cfg = db.get_monitor_config(conn)

    energy = compute_energy_status(conn, target)
    health_ov = get_health_overview(conn, days=d_count, limit=240, end_date=datetime.date.fromisoformat(target))
    today_screen = _collect_day_screen_buckets(conn, target, cfg)
    core_prog = _today_core_progress(conn, target, cfg)

    sleep_focus_series, workout_ov = _daily_series(conn, target, d_count, cfg, today_screen)

    sessions_today = [
        format_focus_session(r)
        for r in conn.execute(
            "SELECT * FROM focus_sessions WHERE started_at LIKE ? ORDER BY id DESC LIMIT 20",
            (f"{target}%",),
        ).fetchall()
    ]
    tasks_pending = _fetch_priority_tasks(conn, target)
    tasks_completed_today = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM study_tasks WHERE status = 'completed' AND completed_at LIKE ? ORDER BY id DESC LIMIT 20",
            (f"{target}%",),
        ).fetchall()
    ]

    goals_all = list_goals(conn)
    output_bal = get_output_balance_status(conn, target, gap_days=int(cfg.get("public_release_gap_days", 5)))
    inter_stats = get_intervention_stats(conn, days=max(14, d_count))
    recent_inter = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM intervention_logs WHERE created_at LIKE ? ORDER BY id DESC LIMIT 20",
            (f"{target}%",),
        ).fetchall()
    ]

    questions: List[str] = []
    if core_prog["done_minutes"] > 0 or tasks_completed_today:
        questions.append("今天最核心推进了哪一步具体产出？")
    else:
        questions.append("今天没有进入 1 小时核心专注的主要阻力是什么？（任务太大 / 精力不足 / 被打断）")
    if inter_stats["choice_counts"].get("stuck", 0) > 0 or today_screen["distraction_minutes"] >= 15:
        questions.append("白天卡住或分心的时段，明天可以用哪一个更小的 8 分钟动作绕过去？")
    if output_bal["needs_public_release_nudge"]:
        questions.append("已连续多天只有学习与内部制作，明天能否用 1 小时整理一个可公开发布的小成果？")
    else:
        questions.append("明天醒来后第一件只要 8 分钟就能动起来的事是什么？")

    return {
        "date": target,
        "days": d_count,
        "generated_at": now_str(),
        "energy": energy,
        "sleep_windows": sleep_windows(conn, energy, cfg),
        "health": {
            "latest": health_ov.get("latest"),
            "latest_sleep": health_ov.get("latest_sleep"),
            "sleep_sessions": health_ov.get("sleep_sessions"),
        },
        "workouts": workout_ov,
        "sleep_focus_series": sleep_focus_series,
        "screen_activities": today_screen["screen_activities"],
        "screen_and_learning": {
            **today_screen,
            "window_switches_10m": app_state.window_switches_last_10m(),
        },
        "focus_and_tasks": {
            "core_progress": core_prog,
            "sessions_today": sessions_today,
            "pending_tasks": tasks_pending,
            "completed_today": tasks_completed_today,
        },
        "goals_and_output": {
            "goals": goals_all,
            "output_balance": output_bal,
        },
        "interventions": {
            "today_logs": recent_inter,
            "stats": inter_stats,
        },
        "review": get_daily_review(conn, target),
        "recent_reviews": list_daily_reviews(conn, limit=7),
        "recent_notes": list_notes(conn, limit=15),
        "suggested_questions": questions[:3],
    }


async def apply_review_plan_async(req: ApplyPlanReq) -> Dict[str, Any]:
    target_date = (req.date or now_dt().strftime("%Y-%m-%d"))[:10]
    next_date = (datetime.datetime.strptime(target_date, "%Y-%m-%d").date() + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    now_s = now_str()
    created_tasks: List[Dict[str, Any]] = []
    updated_tasks: List[Dict[str, Any]] = []
    created_notes: List[Dict[str, Any]] = []

    with db.transaction() as conn:
        for tid in req.postpone_task_ids:
            conn.execute(
                "UPDATE study_tasks SET scheduled_date = ?, status = CASE WHEN status = 'overdue' THEN 'pending' ELSE status END WHERE id = ?",
                (next_date, int(tid)),
            )

        for t in req.tasks:
            tier = t.priority_tier if t.priority_tier in ("core", "secondary", "normal") else "normal"
            tkind = t.task_kind if t.task_kind in ("build", "study", "general") else "general"
            st = t.status if t.status in ("pending", "active", "completed", "overdue") else "pending"
            sdate = (t.scheduled_date or target_date)[:10]
            if t.task_id is not None:
                conn.execute(
                    """
                    UPDATE study_tasks
                    SET title = ?, subject = ?, planned_minutes = ?, priority_tier = ?,
                        task_kind = ?, first_step_8m = ?, project_id = ?, scheduled_date = ?,
                        is_recovery = ?, status = ?
                    WHERE id = ?
                    """,
                    (
                        t.title.strip(),
                        t.subject.strip() or "核心任务",
                        max(5, int(t.planned_minutes)),
                        tier,
                        tkind,
                        t.first_step_8m.strip(),
                        t.project_id,
                        sdate,
                        1 if t.is_recovery else 0,
                        st,
                        int(t.task_id),
                    ),
                )
                row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (int(t.task_id),)).fetchone()
                if row:
                    updated_tasks.append(dict(row))
            else:
                cur = conn.execute(
                    """
                    INSERT INTO study_tasks (
                        title, subject, planned_minutes, scheduled_time, deadline, strictness, status,
                        project_id, priority_tier, task_kind, first_step_8m, is_recovery, scheduled_date, created_at
                    ) VALUES (?, ?, ?, '', '', 'normal', ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        t.title.strip(),
                        t.subject.strip() or "核心任务",
                        max(5, int(t.planned_minutes)),
                        st,
                        t.project_id,
                        tier,
                        tkind,
                        t.first_step_8m.strip(),
                        1 if t.is_recovery else 0,
                        sdate,
                        now_s,
                    ),
                )
                row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
                if row:
                    created_tasks.append(dict(row))

        if req.recovery_mode is not None:
            mode_val = "recovery" if req.recovery_mode else "normal"
            app_state.manual_day_mode[target_date] = mode_val
            conn.execute(
                """
                INSERT INTO daily_reviews (review_date, day_mode, source, created_at, updated_at)
                VALUES (?, ?, 'ai_mcp', ?, ?)
                ON CONFLICT(review_date) DO UPDATE SET day_mode = excluded.day_mode, updated_at = excluded.updated_at
                """,
                (target_date, mode_val, now_s, now_s),
            )

        if req.next_first_step is not None or req.next_core_task is not None:
            conn.execute(
                """
                INSERT INTO daily_reviews (review_date, next_first_step, next_core_task, source, created_at, updated_at)
                VALUES (?, ?, ?, 'ai_mcp', ?, ?)
                ON CONFLICT(review_date) DO UPDATE SET
                    next_first_step = CASE WHEN excluded.next_first_step != '' THEN excluded.next_first_step ELSE daily_reviews.next_first_step END,
                    next_core_task = CASE WHEN excluded.next_core_task != '' THEN excluded.next_core_task ELSE daily_reviews.next_core_task END,
                    updated_at = excluded.updated_at
                """,
                (
                    target_date,
                    (req.next_first_step or "").strip(),
                    (req.next_core_task or "").strip(),
                    now_s,
                    now_s,
                ),
            )

        for n in req.notes:
            nt = create_note(
                conn,
                NoteReq(
                    title=n.title,
                    content=n.content,
                    tags=n.tags,
                    source=n.source or "review",
                    review_date=target_date,
                ),
            )
            created_notes.append(nt)

    alarm_res = None
    if req.bedtime_alarm:
        try:
            bh, bm, hhmm = parse_hhmm(req.bedtime_alarm)
            from evoke.services.band_manager import band_manager

            if band_manager.connected:
                alarm_res = await band_manager.run(
                    lambda b: b.add_alarm(hour=bh, minute=bm, label="准时休息", mode="once", enabled=True)
                )
        except Exception:
            alarm_res = None

    event_bus.broadcast("workbench_update", {"date": target_date, "reason": "plan_applied"})
    event_bus.broadcast("review_updated", {"review_date": target_date})
    return {
        "ok": True,
        "date": target_date,
        "postponed_count": len(req.postpone_task_ids),
        "created_tasks": created_tasks,
        "updated_tasks": updated_tasks,
        "created_notes": created_notes,
        "bedtime_alarm_result": alarm_res,
    }


async def handle_distraction_choice(
    choice: str,
    app_or_domain: str = "",
    note: str = "",
    intervention_id: Optional[int] = None,
) -> Dict[str, Any]:
    ch = (choice or "").strip().lower()
    if ch not in ("stuck", "tired", "research"):
        raise DomainValidationError("分心选择仅支持 stuck / tired / research")

    now = now_dt()
    now_s = now.strftime("%Y-%m-%d %H:%M:%S")
    pending = app_state.pending_distraction_prompt or {}
    target_app = (app_or_domain or pending.get("app_or_domain") or app_state.current_mac_app.get("display_label") or "").strip()

    with db.transaction() as conn:
        energy = compute_energy_status(conn)
        iid = intervention_id or pending.get("intervention_id")
        if iid:
            conn.execute(
                "UPDATE intervention_logs SET user_choice = ?, choice_at = ? WHERE id = ?",
                (ch, now_s, int(iid)),
            )
        else:
            log_intervention(
                conn,
                trigger_type="distraction_prompt",
                strategy=f"choice_{ch}",
                message=note or target_app,
                energy_score=energy["energy_score"],
                energy_level=energy["energy_level"],
                user_choice=ch,
                meta={"app_or_domain": target_app},
            )

    app_state.pending_distraction_prompt = None
    app_state.distraction_streak_sec = 0

    msg = ""
    if ch == "research":
        pat = target_app.split(" · ")[-1].strip() if " · " in target_app else target_app
        if pat:
            app_state.add_temp_whitelist(pat, ttl_min=120)
        msg = f"「{pat or '当前页面'}」暂停提醒 2 小时，期间不自动计为专注"
    elif ch == "tired":
        app_state.rest_until = now + datetime.timedelta(minutes=15)
        msg = "已开启 15 分钟正式休息，期间不再报警"
    else:
        msg = "已记录任务卡点，请在工作台用 2 步拆解当前难点"
        event_bus.broadcast("stuck_help", {"app_or_domain": target_app, "note": note, "at": now_s})

    db.log_action("user_choice", f"distraction:{ch}", "ok", msg)
    event_bus.broadcast("workbench_update", {"reason": f"distraction_{ch}", "message": msg})
    await sync_rpk_state_bg(alert_text=msg[:20], launch=False)
    return {
        "ok": True,
        "choice": ch,
        "message": msg,
        "rest_until": app_state.rest_until.strftime("%Y-%m-%d %H:%M:%S") if app_state.rest_until else None,
        "temp_whitelist": app_state.list_temp_whitelist(),
    }
