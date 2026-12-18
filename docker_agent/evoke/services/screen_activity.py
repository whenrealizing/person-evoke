"""Infer activities from foreground app samples without changing task status."""
from __future__ import annotations

import datetime as dt
import sqlite3
from collections import defaultdict

from evoke.services.activity_labels import identify_activity
from evoke.services.context_service import load_device_map, parse_ts_safe, sum_intervals_sec
from evoke.utils import now_dt

LABELS = {
    "english": "英语听力",
    "development": "项目开发",
    "markets": "看盘",
    "writing": "撰写 X 帖子",
}
TASK_WORDS = {
    "english": ("英语", "英文听力", "精听", "泛听", "跟读", "english"),
    "development": ("开发", "编程", "代码", "迭代", "修复"),
    "markets": ("看盘", "交易", "量化", "行情"),
    "writing": ("发帖", "推文", "发推", "x 帖子", "x 上发布"),
}


def task_activity(task: dict) -> str:
    text = f"{task.get('subject', '')} {task.get('title', '')}".lower()
    return next((key for key, words in TASK_WORDS.items() if any(w in text for w in words)), "")


def screen_activities(conn: sqlite3.Connection, date: str) -> list[dict]:
    start = dt.datetime.fromisoformat(date)
    now = now_dt()
    stop = min(now, start + dt.timedelta(days=1))
    if stop <= start:
        return []
    hidden = {key for key, dev in load_device_map(conn).items() if dev.get("hidden")}
    rows = conn.execute(
        """SELECT device_id, app_name, bundle_id, detail, category, event_type,
                  started_at, ended_at, duration_sec FROM telemetry_events
           WHERE started_at >= ? AND started_at < ? AND ended_at > ?
             AND event_type IN ('app_usage', 'idle', 'screen_lock')
           ORDER BY ended_at, id""",
        (str(start - dt.timedelta(days=1)), str(stop), str(start)),
    )
    intervals = defaultdict(list)
    apps = defaultdict(set)
    latest = {}
    for row in rows:
        device = row["device_id"]
        if device in hidden:
            continue
        end = parse_ts_safe(row["ended_at"])
        begin = parse_ts_safe(row["started_at"])
        if not begin or not end or end <= begin or begin >= stop:
            continue
        latest[device] = None
        if row["event_type"] != "app_usage" or row["category"] in ("idle", "idle_or_away"):
            continue
        kind = identify_activity(row["app_name"], row["bundle_id"], row["detail"])
        if not kind:
            continue
        if row["duration_sec"] > 0:
            begin = max(begin, end - dt.timedelta(seconds=row["duration_sec"]))
        begin, end = max(start, begin), min(stop, end)
        if end <= begin:
            continue
        intervals[kind].append((begin, end))
        apps[kind].add("每日英语听力" if kind == "english" else row["app_name"])
        if (now - end).total_seconds() <= 30 and date == str(now.date()):
            latest[device] = kind
    results = []
    for kind, spans in intervals.items():
        results.append({
            "kind": kind, "label": LABELS[kind], "apps": sorted(apps[kind]),
            "active": kind in latest.values(),
            "seconds": int(sum_intervals_sec(spans)),
            "last_at": str(max(end for _, end in spans)),
        })
    return sorted(results, key=lambda r: (r["active"], r["last_at"]), reverse=True)
