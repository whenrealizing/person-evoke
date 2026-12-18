import datetime as dt

from evoke.db import db
from evoke.services import screen_activity
from evoke.services.context_service import classify_mac_app
from evoke.services.activity_labels import identify_activity


def test_listening_is_learning_with_no_manual_timer(client, monkeypatch):
    day = "2026-12-18"
    now = dt.datetime.fromisoformat(day + " 10:12:00")
    monkeypatch.setattr(screen_activity, "now_dt", lambda: now)
    assert classify_mac_app("每日英语听力", "com.eusoft.ting.en", {}) == ("focus", "每日英语听力")
    assert identify_activity("ting-en", "com.eusoft.ting-en") == "english"
    assert identify_activity("每日听力") == "english"
    client.post("/api/study/tasks", json={"title":"英语精听 + 散步", "scheduled_date":day})
    with db.transaction() as conn:
        conn.executemany(
            """INSERT INTO telemetry_events
            (device_id, source, event_type, app_name, bundle_id, started_at, ended_at, duration_sec)
            VALUES (?, 'test', ?, ?, ?, ?, ?, ?)""",
            [
                ("mac-local", "app_usage", "每日英语听力", "com.eusoft.ting.en", day+" 10:00:00", day+" 10:12:00", 720),
                ("apple-phone", "app_usage", "ting-en", "com.eusoft.ting-en", day+" 10:02:00", day+" 10:06:00", 240),
                ("apple-phone", "idle", "每日听力", "", day+" 10:06:00", day+" 10:12:00", 360),
            ],
        )
    workbench = client.get("/api/workbench?date="+day).json()
    assert workbench["top_tasks"][0]["activity_kind"] == "english"
    assert workbench["top_tasks"][0]["status"] == "pending"
    assert workbench["active_focus"] is None
    activity, = workbench["screen_activities"]
    assert activity["seconds"] == 720 and activity["active"]
    assert activity["apps"] == ["每日英语听力"]
    bundle = client.get("/api/review/bundle?date="+day).json()
    assert bundle["screen_activities"] == [activity]
    assert bundle["screen_and_learning"]["study_minutes"] == 12
    assert bundle["sleep_focus_series"][-1]["activity_seconds"] == {"english": 720}
    monkeypatch.setattr(screen_activity, "now_dt", lambda: now + dt.timedelta(minutes=5))
    assert not client.get("/api/workbench?date="+day).json()["screen_activities"][0]["active"]


def test_app_switch_and_lock_end_live_activity(client, monkeypatch):
    now = dt.datetime(2026,12,18,12,0)
    monkeypatch.setattr(screen_activity, "now_dt", lambda: now)
    with db.transaction() as conn:
        for i, (event, app) in enumerate([("app_usage","每日听力"), ("app_usage","Binance"), ("screen_lock","锁屏")]):
            conn.execute(
                """INSERT INTO telemetry_events
                (device_id, source, event_type, app_name, started_at, ended_at, duration_sec)
                VALUES ('mac-local','test',?,?,?,?,10)""",
                (event,app,str(now-dt.timedelta(seconds=30-i*10)),str(now-dt.timedelta(seconds=20-i*10))),
            )
            acts = screen_activity.screen_activities(conn,"2026-12-18")
            assert [a["kind"] for a in acts if a["active"]] == [["english"],["markets"],[]][i]
    assert identify_activity("X") == ""
    assert identify_activity("Google Chrome · x.com", detail="https://x.com/compose/post") == "writing"
    assert identify_activity("Cursor") == "development"


def test_exclusive_screen_time_and_sleep_boundaries(client):
    day = "2025-01-02"
    before = "2025-01-01"
    with db.transaction() as conn:
        conn.execute("""INSERT INTO sleep_sessions
          (bed_ts,bed_at,wakeup_ts,wakeup_at,total_minutes,updated_at)
          VALUES(1,?,2,?,480,?)""", (day+" 00:10:00",day+" 08:10:00",day+" 09:00:00"))
        conn.executemany("""INSERT INTO telemetry_events
          (device_id,source,event_type,app_name,category,started_at,ended_at,duration_sec)
          VALUES (?,'test','app_usage',?,?,?,?,?)""", [
            ("phone","X","distraction",before+" 23:50:00",day+" 00:20:00",1800),
            ("mac","Cursor","focus",day+" 08:50:00",day+" 09:20:00",1800),
            ("pad","Cursor","focus",day+" 08:52:00",day+" 09:01:00",540),
            ("phone","X","distraction",day+" 09:00:00",day+" 09:05:00",300),
        ])
    bundle = client.get("/api/review/bundle?date="+day).json()
    stats = bundle["screen_and_learning"]
    assert (stats["screen_minutes"],stats["focus_minutes"],stats["mixed_minutes"]) == (50,25,5)
    assert stats["focus_ratio_percent"] == 56
    windows = bundle["sleep_windows"]
    assert windows["before"]["distraction_minutes"] == 20
    assert windows["after"]["focus_minutes"] == 15
    assert windows["overlap_minutes"] == 10
    hours = client.get("/api/insights/rhythm?date="+day).json()["hours"]
    assert hours[8]["focus_min"] == 10 and hours[9]["focus_min"] == 15
    assert hours[9]["mixed_min"] == 5


def test_no_focus_denominator(client):
    bundle = client.get("/api/review/bundle?date=2025-01-02").json()
    assert bundle["screen_and_learning"]["focus_ratio_percent"] is None
    assert all(x["focus_ratio_percent"] is None for x in bundle["sleep_focus_series"])
    assert bundle["sleep_windows"] == {}


def test_overview_date_range_and_empty_state(client):
    data = client.get("/api/insights/overview?date=2025-01-02&days=30").json()
    assert len(data["hours"]) == 24 and len(data["series"]) == 30
    assert data["date"] == data["series"][-1]["date"] == "2025-01-02"
    assert not data["series"][-1]["steps_recorded"]
    assert data["screen"]["focus_ratio_percent"] is None
    assert client.get("/api/insights/overview?days=31").status_code == 422
    assert client.get("/api/insights/overview?date=invalid").status_code == 422


def test_timeline_keeps_single_mac_samples_without_filling_outages(client):
    day = "2025-01-02"
    with db.transaction() as conn:
        conn.executemany(
            """INSERT INTO telemetry_events
            (device_id,source,event_type,app_name,category,started_at,ended_at,duration_sec)
            VALUES ('mac-local','mac_bridge','app_usage',?,?,?,?,10)""",
            [(app, category, day+" "+start, day+" "+end) for app, category, start, end in [
                ("每日英语听力", "focus", "10:00:00", "10:00:10"),
                ("Gemini", "neutral", "10:00:10", "10:00:20"),
                ("每日英语听力", "focus", "10:00:20", "10:00:30"),
                ("每日英语听力", "focus", "10:01:20", "10:01:30"),
                ("每日英语听力", "focus", "10:01:29", "10:01:39"),
            ]],
        )
    data = client.get("/api/timeline?date="+day).json()
    assert [(s["title"], s["duration_sec"]) for s in data["segments"]] == [
        ("每日英语听力", 10), ("Gemini", 10), ("每日英语听力", 10), ("每日英语听力", 19)
    ]
    assert screen_activity_seconds(client, day) == 39


def screen_activity_seconds(client, day):
    activity, = client.get("/api/workbench?date="+day).json()["screen_activities"]
    assert activity["kind"] == "english"
    return activity["seconds"]
