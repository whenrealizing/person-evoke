"""Shared daily timer, goal and energy calculations for web, reminders and band."""
import datetime
import sqlite3
from typing import Any, Dict, List, Optional

from evoke.db import db
from evoke.services.health_service import get_health_overview
from evoke.state import app_state
from evoke.utils import now_dt


def _focus_minutes_for_date(conn: sqlite3.Connection, date_str: str) -> float:
    start = datetime.datetime.fromisoformat(date_str)
    stop = min(start + datetime.timedelta(days=1), now_dt())
    if stop <= start:
        return 0.0
    rows = conn.execute(
        """SELECT planned_minutes, started_at, ends_at FROM focus_sessions
           WHERE started_at < ? AND ends_at > ? AND status IN ('active','completed')
           AND COALESCE(session_kind, 'focus') != 'rest_15m' ORDER BY started_at""",
        (str(stop), str(start)),
    )
    # Clip to the requested local day and merge overlapping timer intervals.
    cursor = start
    seconds = 0.0
    for row in rows:
        try:
            begin = datetime.datetime.fromisoformat(row["started_at"])
            end = min(stop, datetime.datetime.fromisoformat(row["ends_at"]),
                      begin + datetime.timedelta(minutes=row["planned_minutes"]))
        except (ValueError, TypeError, OverflowError):
            continue
        seconds += max(0, (end - max(cursor, begin)).total_seconds())
        cursor = max(cursor, end)
    return round(seconds / 60, 1)


def _today_core_progress(conn: sqlite3.Connection, date_str: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    target_min = max(15, int(cfg.get("core_focus_target_min", 60)))
    done_min = _focus_minutes_for_date(conn, date_str)
    core_done_task = conn.execute(
        """
        SELECT COUNT(*) FROM study_tasks
        WHERE status = 'completed'
          AND priority_tier = 'core'
          AND completed_at LIKE ?
        """,
        (f"{date_str}%",),
    ).fetchone()[0]
    core_completed = (done_min >= target_min) or (int(core_done_task or 0) > 0)
    pct = min(100, round((done_min / target_min) * 100)) if target_min > 0 else 100
    free_mode = bool(cfg.get("auto_free_mode_enabled", True)) and core_completed
    return {
        "done_minutes": done_min,
        "target_minutes": target_min,
        "percent": pct,
        "core_tasks_completed": int(core_done_task or 0),
        "core_completed": core_completed,
        "free_mode_active": free_mode,
    }


def compute_energy_status(conn: sqlite3.Connection, date_str: Optional[str] = None) -> Dict[str, Any]:
    target_date = (date_str or now_dt().strftime("%Y-%m-%d"))[:10]
    cfg = db.get_monitor_config(conn)

    sleep_row = conn.execute(
        "SELECT * FROM sleep_sessions WHERE substr(wakeup_at, 1, 10) = ? ORDER BY total_minutes DESC, wakeup_ts DESC LIMIT 1",
        (target_date,),
    ).fetchone()
    health_ov = get_health_overview(conn, days=3, limit=80, end_date=datetime.date.fromisoformat(target_date))
    latest_h = health_ov.get("latest") or {}

    sleep_min = int(sleep_row["total_minutes"]) if sleep_row and sleep_row["total_minutes"] is not None else None
    deep_min = int(sleep_row["deep_minutes"]) if sleep_row and sleep_row["deep_minutes"] is not None else 0
    sleep_quality = sleep_row["sleep_quality"] if sleep_row else None
    wakeup_at = str(sleep_row["wakeup_at"]) if sleep_row else ""
    bed_at = str(sleep_row["bed_at"]) if sleep_row else ""

    score = 72
    reasons: List[str] = []
    if sleep_min is not None:
        if sleep_min >= 450:
            score = 88
            reasons.append(f"睡眠充足 ({sleep_min / 60:.1f}h)")
        elif sleep_min >= 390:
            score = 78
            reasons.append(f"睡眠良好 ({sleep_min / 60:.1f}h)")
        elif sleep_min >= 330:
            score = 62
            reasons.append(f"睡眠偏短 ({sleep_min / 60:.1f}h)")
        elif sleep_min >= 300:
            score = 52
            reasons.append(f"睡眠不足 ({sleep_min / 60:.1f}h)")
        else:
            score = 36
            reasons.append(f"昨晚睡眠不足 5 小时 ({sleep_min / 60:.1f}h)")

        deep_ratio = (deep_min / sleep_min) if sleep_min > 0 else 0.0
        if deep_ratio >= 0.22:
            score += 6
            reasons.append(f"深睡比例佳 ({round(deep_ratio * 100)}%)")
        elif sleep_min >= 240 and sleep_row["deep_minutes"] is not None and deep_ratio < 0.12:
            score -= 8
            reasons.append(f"深睡偏少 ({round(deep_ratio * 100)}%)")

        if sleep_quality is not None:
            sq = int(sleep_quality)
            if sq >= 80:
                score += 4
            elif sq < 60:
                score -= 6
    else:
        reasons.append("暂无昨晚手环睡眠数据，按标准基线评估")

    stress = latest_h.get("stress_score") if (latest_h.get("stress_at") or "")[:10] == target_date else None
    if stress is not None:
        if int(stress) >= 70:
            score -= 10
            reasons.append(f"压力指数偏高 ({stress})")
        elif int(stress) <= 35:
            score += 4

    hr = latest_h.get("heart_rate_bpm") if (latest_h.get("heart_rate_at") or "")[:10] == target_date else None
    if hr is not None and int(hr) >= 92:
        score -= 6
        reasons.append(f"心率偏高 ({hr}bpm)")

    spo2 = latest_h.get("spo2_percent") if (latest_h.get("spo2_at") or "")[:10] == target_date else None
    if spo2 is not None and int(spo2) < 92:
        score -= 8
        reasons.append(f"血氧偏低 ({spo2}%)")

    score = max(15, min(100, int(round(score))))

    # Only count days with an explicit plan.
    d_cur = datetime.datetime.strptime(target_date, "%Y-%m-%d").date()
    missed_streak = 0
    for offset in (1, 2):
        prev_d = (d_cur - datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
        f_min = _focus_minutes_for_date(conn, prev_d)
        done_tasks = conn.execute(
            "SELECT COUNT(*) FROM study_tasks WHERE status = 'completed' AND completed_at LIKE ?",
            (f"{prev_d}%",),
        ).fetchone()[0]
        # Passive telemetry and old backlog items do not imply a commitment.
        planned = conn.execute(
            """SELECT 1 FROM study_tasks WHERE scheduled_date = ?
               OR (COALESCE(scheduled_date, '') = '' AND substr(deadline, 1, 10) = ?) LIMIT 1""",
            (prev_d, prev_d),
        ).fetchone()
        if planned and f_min < 20 and done_tasks == 0:
            missed_streak += 1
        else:
            break

    if score < 55 or (sleep_min is not None and sleep_min < 300):
        energy_level = "low"
    elif score >= 80:
        energy_level = "high"
    else:
        energy_level = "normal"

    rev_row = conn.execute("SELECT day_mode FROM daily_reviews WHERE review_date = ?", (target_date,)).fetchone()
    manual_override = app_state.manual_day_mode.get(target_date)
    if manual_override in ("normal", "recovery"):
        rec_mode = manual_override
    elif rev_row and rev_row["day_mode"] in ("normal", "recovery"):
        rec_mode = str(rev_row["day_mode"])
    elif energy_level == "low" or missed_streak >= 2:
        rec_mode = "recovery"
    else:
        rec_mode = "normal"

    if missed_streak >= 2 and "连续两天未完成核心计划" not in reasons:
        reasons.append("连续两天未完成计划，建议先保住节奏")

    bedtime = str(cfg.get("bedtime_target", "23:30"))
    suggestion = ""
    if rec_mode == "recovery":
        lead = f"昨晚睡眠仅 {sleep_min / 60:.1f} 小时" if (sleep_min is not None and sleep_min < 330) else (
            "连续两天节奏中断" if missed_streak >= 2 else f"今日精力分 {score}/100 偏低"
        )
        suggestion = f"{lead}，建议把重度任务顺延到明天，今天只保留 15 分钟轻量记录与散步，今晚 {bedtime} 手环提醒休息。"

    return {
        "date": target_date,
        "energy_score": score,
        "energy_estimated": sleep_min is not None,
        "energy_level": energy_level,
        "recommended_mode": rec_mode,
        "sleep_minutes": sleep_min,
        "deep_minutes": deep_min,
        "sleep_quality": sleep_quality,
        "bed_at": bed_at,
        "wakeup_at": wakeup_at,
        "consecutive_missed_days": missed_streak,
        "reasons": reasons,
        "recovery_suggestion": suggestion,
    }
