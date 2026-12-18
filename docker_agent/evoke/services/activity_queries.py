"""Read models for the Mac summary and cross-device activity trends."""
from __future__ import annotations

import datetime
from typing import Any, Dict

from evoke.db import db
from evoke.services.activity_metrics import mac_totals
from evoke.services.activity_storage import day_bounds
from evoke.services.context_service import rebuild_daily_timeline
from evoke.state import app_state
from evoke.utils import now_dt


def get_context_stats(days: int = 7) -> Dict[str, Any]:
    days_clamped = max(1, min(days, 90))
    now_val = now_dt()
    start_dt = (now_val - datetime.timedelta(days=days_clamped - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    start_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as conn:
        days_to_refresh = conn.execute(
            "SELECT day FROM activity_days WHERE dirty=1 AND day BETWEEN ? AND ?",
            (start_str[:10], str(now_val.date())),
        ).fetchall()
        for row in days_to_refresh:
            rebuild_daily_timeline(conn, row["day"])
        period = (start_str[:10], str(now_val.date()))
        state_rows = conn.execute(
            "SELECT state, SUM(duration_sec) AS secs FROM activity_trends WHERE day BETWEEN ? AND ? GROUP BY state",
            period,
        ).fetchall()
        dev_rows = conn.execute(
            "SELECT primary_device, SUM(duration_sec) AS secs FROM activity_trends WHERE day BETWEEN ? AND ? GROUP BY primary_device",
            period,
        ).fetchall()
        top_rows = conn.execute(
            """
            SELECT title, state, primary_device, SUM(duration_sec) AS secs
            FROM activity_trends
            WHERE day BETWEEN ? AND ? AND state != 'idle_or_away'
            GROUP BY title, state, primary_device
            ORDER BY secs DESC
            LIMIT 15
            """,
            period,
        ).fetchall()
        health_rows = conn.execute(
            """
            SELECT substr(created_at, 1, 10) AS day,
                   MAX(steps) AS max_steps,
                   ROUND(AVG(heart_rate_bpm)) AS avg_hr,
                   MAX(calories) AS max_calories
            FROM health_snapshots
            WHERE created_at >= ?
            GROUP BY day
            ORDER BY day DESC
            """,
            (start_str,),
        ).fetchall()
        return {
            "ok": True,
            "days": days_clamped,
            "since": start_str,
            "by_state_minutes": {r["state"]: round(int(r["secs"] or 0) / 60, 1) for r in state_rows},
            "by_device_minutes": {r["primary_device"]: round(int(r["secs"] or 0) / 60, 1) for r in dev_rows},
            "top_activities": [
                {
                    "title": r["title"],
                    "state": r["state"],
                    "device": r["primary_device"],
                    "minutes": round(int(r["secs"] or 0) / 60, 1),
                }
                for r in top_rows
            ],
            "daily_health": [dict(r) for r in health_rows],
        }


def activity_summary() -> Dict[str, Any]:
    today_prefix = now_dt().strftime("%Y-%m-%d")
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        totals = mac_totals(conn, today_prefix)
        top_rows = conn.execute(
            "SELECT app_name, category, SUM(duration_sec) AS secs FROM mac_activity_history WHERE created_at >= ? AND created_at < ? GROUP BY app_name, category ORDER BY secs DESC LIMIT 8",
            day_bounds(today_prefix),
        ).fetchall()

    live_win = dict(app_state.current_mac_app) if cfg.get("mac_monitor_enabled", True) else {}
    return {
        "ok": True,
        "current_app": live_win,
        "distraction_streak_sec": app_state.distraction_streak_sec,
        "focus_minutes": totals.focus,
        "distraction_minutes": totals.distraction,
        "neutral_minutes": totals.neutral,
        "focus_ratio_percent": totals.ratio,
        "foreground_share_percent": totals.foreground_share,
        "top_apps": [
            {"app_name": r["app_name"], "category": r["category"], "minutes": round(int(r["secs"] or 0) / 60, 1)}
            for r in top_rows
        ],
    }
