from __future__ import annotations

import datetime
from pathlib import Path

from evoke.db import db
from evoke.services.context_service import (
    classify_mac_app,
    merge_intervals,
    rebuild_daily_timeline,
    subtract_intervals,
)


def _dt(hour: int, minute: int = 0) -> datetime.datetime:
    return datetime.datetime(2026, 5, 1, hour, minute, 0)


def test_merge_and_subtract_intervals() -> None:
    merged = merge_intervals(
        [
            (_dt(9, 0), _dt(10, 0)),
            (_dt(9, 30), _dt(10, 30)),
            (_dt(11, 0), _dt(11, 30)),
        ]
    )
    assert merged == [(_dt(9, 0), _dt(10, 30)), (_dt(11, 0), _dt(11, 30))]

    remaining = subtract_intervals(
        (_dt(9, 0), _dt(12, 0)),
        [(_dt(9, 30), _dt(10, 0)), (_dt(11, 0), _dt(12, 30))],
    )
    assert remaining == [(_dt(9, 0), _dt(9, 30)), (_dt(10, 0), _dt(11, 0))]


def test_classify_mac_app_rules() -> None:
    cfg = {
        "distraction_blacklist": "wechat,steam",
        "focus_whitelist": "vscode,cursor,xcode",
        "distraction_url_blacklist": "bilibili.com,youtube.com",
        "focus_url_whitelist": "github.com,docs.",
    }
    state_focus, label_focus = classify_mac_app("Cursor", "com.todesktop.230313mzl4w4u92", cfg)
    assert state_focus == "focus"
    assert label_focus == "Cursor"

    state_dist, _ = classify_mac_app(
        "Google Chrome",
        "com.google.Chrome",
        cfg,
        tab_title="Bilibili 首页",
        tab_url="https://www.bilibili.com/video/BV1xx",
    )
    assert state_dist == "distraction"

    state_neutral, _ = classify_mac_app("Finder", "com.apple.finder", cfg)
    assert state_neutral == "neutral"


def test_rebuild_daily_timeline_persists_segments(temp_db_path: Path) -> None:
    bed_dt = datetime.datetime(2026, 5, 1, 1, 0, 0)
    wake_dt = datetime.datetime(2026, 5, 1, 8, 0, 0)
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO devices (device_id, name, device_type, platform, status, last_seen_at)
            VALUES ('mac-local', 'MacBook', 'desktop', 'macos', 'online', '2026-05-01 10:00:00')
            """
        )
        conn.execute(
            """
            INSERT INTO telemetry_events
                (device_id, source, event_type, app_name, bundle_id, detail, category,
                 started_at, ended_at, duration_sec, payload_json)
            VALUES
                ('mac-local', 'host_context', 'app_usage', 'Cursor', 'com.todesktop.cursor',
                 'main.py', 'focus', '2026-05-01 09:00:00', '2026-05-01 09:45:00',
                 2700, '{}')
            """
        )
        conn.execute(
            """
            INSERT INTO sleep_sessions
                (bed_ts, bed_at, wakeup_ts, wakeup_at, total_minutes, deep_minutes, light_minutes, rem_minutes, awake_minutes, stages_json, updated_at)
            VALUES (?, '2026-05-01 01:00:00', ?, '2026-05-01 08:00:00', 420, 120, 220, 80, 0, '[]', '2026-05-01 08:05:00')
            """,
            (int(bed_dt.timestamp()), int(wake_dt.timestamp())),
        )

    with db.connect() as conn:
        timeline = rebuild_daily_timeline(conn, "2026-05-01")
        assert timeline["date"] == "2026-05-01"
        assert timeline["wall_clock_summary"]["focus_min"] >= 45.0
        assert timeline["wall_clock_summary"]["sleep_min"] >= 420.0
        assert len(timeline["sleep_windows"]) == 1
        assert len(timeline["segments"]) >= 1
