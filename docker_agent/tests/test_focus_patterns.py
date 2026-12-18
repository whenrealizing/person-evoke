import datetime as dt

from evoke.db import db
from evoke.services import focus_experiments as experiments
from evoke.services.activity_labels import describe_activity
from evoke.services.focus_patterns import analyze_day, best_hours


def test_run_gap_interrupt_and_recovery(client):
    base = dt.datetime(2025, 4, 1, 9, 55)
    def span(start, end, work=True):
        return (base+dt.timedelta(seconds=start),base+dt.timedelta(seconds=end),
                "build_output" if work else "distraction", "Cursor" if work else "X")
    data = analyze_day([span(0, 240),span(250, 370),span(370, 410, False),
                        span(410, 480),span(480, 520, False),span(520, 820),
                        span(820, 890, False),span(1000, 1160)])
    assert data["longest_seconds"] == 360
    assert data["by_hour"] == {9:290, 10:370}
    assert [cut["recovery_seconds"] for cut in data["interruptions"]] == [150, None]
    assert data["median_seconds"] == 150
    assert analyze_day([])["longest_seconds"] is None
    assert not analyze_day([span(0,200),span(216,450)])["blocks"]
    assert len(analyze_day([span(0,300),span(300,329,False)])["interruptions"]) == 0


def test_hour_rank_and_missing_days(client):
    daily = {"2025-04-01":{"longest_seconds":3600,"by_hour":{10:2500,11:400}},
             "2025-04-02":{"longest_seconds":None,"by_hour":{}},
             "2025-04-03":{"longest_seconds":700,"by_hour":{11:700,12:300}}}
    ranks = best_hours(daily,dt.datetime(2025,4,3,12,15))
    assert [r["hour"] for r in ranks] == [11,10]
    assert ranks[0] == {"hour":11,"observed":2,"days":2,"mean_seconds":550}


def test_concrete_activity(client):
    assert describe_activity("Gemini") == "AI 助手 · Gemini"
    assert describe_activity("Binance") == "看盘 · Binance"
    assert describe_activity("未知工具") == "未知工具"
    assert describe_activity("微信 + X").startswith("同时使用")
    with db.transaction() as conn:
        conn.execute("""INSERT INTO telemetry_events
            (device_id,source,event_type,app_name,category,started_at,ended_at,duration_sec)
            VALUES ('phone','test','app_usage','X','distraction','2025-04-01 01:00:00','2025-04-01 01:26:40',1600)""")
        conn.execute("""INSERT INTO sleep_sessions(bed_ts,bed_at,wakeup_ts,wakeup_at,total_minutes,updated_at)
            VALUES(1,'2025-04-01 01:30:00',2,'2025-04-01 09:30:00',480,'2025-04-01 10:00:00')""")
        assert experiments.sample(conn,dt.date(2025,4,1),"bed_social",{}) == 1600
    d = client.get("/api/insights/overview?date=2025-04-01").json()
    assert d["windows"]["before"]["activities"] == d["hours"][1]["activities"]
    assert d["windows"]["before"]["activities"][0]["label"] == "社交浏览 · X"


def test_tracking_compares_complete_days_only(client,monkeypatch):
    start = dt.datetime(2025,3,10,12)
    monkeypatch.setattr(experiments,"now_dt",lambda:start)
    url = "/api/insights/experiments"
    def change(action):
        assert client.post(url,json={"action":action,"metric":"longest"}).json()["ok"]
    change("start")
    change("start")
    with db.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM focus_experiments").fetchone()[0] == 1
        for offset in (-7,-4,-1,0,1,2,3,4):
            day = start + dt.timedelta(days=offset)
            seconds = 1800 if offset < 0 else 2400
            conn.execute("""INSERT INTO telemetry_events
              (device_id,source,event_type,app_name,category,started_at,ended_at,duration_sec)
              VALUES ('mac','test','app_usage','Cursor','focus',?,?,?)""",
              (str(day),str(day+dt.timedelta(seconds=seconds)),seconds))
    with db.connect() as conn:
        def report():
            return experiments.experiment_report(conn,{})["longest"]
        assert report()["after"]["days"] == 0
        monkeypatch.setattr(experiments,"now_dt",lambda:start+dt.timedelta(days=3))
        assert report()["delta"] is None
        monkeypatch.setattr(experiments,"now_dt",lambda:start+dt.timedelta(days=4))
        assert report()["after"]["days"] == 3
        assert report()["delta"] == 600
        change("stop")
        assert report()["status"] == "stopped"
        assert client.post(url,json={"action":"start","metric":"unknown"}).status_code == 422


def test_foreground_coverage_and_switches(client):
    from evoke.services.focus_stats import summarize
    from evoke.services.activity_metrics import MacTotals
    from evoke.services.study_service import build_rpk_state_payload

    start = dt.datetime(2025, 4, 1, 9)
    def at(seconds):
        return start + dt.timedelta(seconds=seconds)

    spans = [(start, at(180), "build_output", "Cursor"),
             (at(180), at(300), "study_input", "Reader"),
             (at(300), at(500), "mixed", "Reader + X"),
             (at(500), at(2800), "neutral", "Unknown"),
             (at(2820), at(3020), "neutral", "Another")]
    stats = summarize(spans)
    assert stats["focus_ratio_percent"] == 100
    assert stats["foreground_share_percent"] == stats["classified_percent"] == 10
    assert MacTotals(5, 0, 45).foreground_share == 10
    assert summarize([])["foreground_share_percent"] is None
    with db.connect() as conn:
        assert build_rpk_state_payload(conn)["rt"] == -1
    patterns = analyze_day(spans)
    assert patterns["switches"] == 1
    assert patterns["quick_returns"] == 0
    hops = analyze_day([(at(a), at(b), "neutral", app) for a, b, app in [
        (0, 30, "A"), (30, 60, "B"), (60, 90, "B"), (90, 110, "A"),
        (110, 180, "B"), (180, 200, "A"), (220, 230, "B")]])
    assert (hops["switches"], hops["quick_returns"]) == (4, 2)
    assert patterns["longest_seconds"] == 300
    assert not patterns["interruptions"]
    other = analyze_day([(at(3600), at(3700), "neutral", "Unknown")])
    assert best_hours({"2025-04-01": patterns, "2025-04-02": other}, at(172800))[0]["observed"] == 1


def test_ai_requires_purpose_and_app_names_do_not_match_titles(client):
    from evoke.config import LEGACY_STUDY_APPS
    from evoke.services.focus_stats import classify_activity_bucket

    with db.transaction() as conn:
        db.save_monitor_config(conn, {"study_app_keywords": LEGACY_STUDY_APPS})
        cfg = db.get_monitor_config(conn)
        for app in ("Gemini", "ChatGPT", "Chrome · gemini.google.com"):
            assert classify_activity_bucket(app, "Code review", "neutral", cfg) == "neutral"
        assert classify_activity_bucket("Chrome · leetcode.com", "", "neutral", cfg) == "study_input"
        custom = db.save_monitor_config(conn, {"study_app_keywords": "Gemini,Reader"})
        assert classify_activity_bucket("Gemini", "", "neutral", custom) == "study_input"


def test_same_tool_detour_excludes_unobserved_and_neutral_seconds(client):
    base = dt.datetime(2025, 4, 1, 9, 57)
    def run(kind="neutral", name="Cursor", duration=40):
        end = base + dt.timedelta(seconds=180)
        back = end + dt.timedelta(seconds=duration)
        return analyze_day([(base, end, "build_output", "Cursor"),
                            (end, back, kind, "Helper"),
                            (back, back + dt.timedelta(seconds=150), "build_output", name)])
    result = run()
    assert result["longest_seconds"] == 330
    assert result["blocks"][0]["detour_seconds"] == 40
    assert result["by_hour"] == {9: 180, 10: 150}
    assert not run("distraction")["blocks"]
    assert not run("mixed")["blocks"]
    assert not run(name="Other")["blocks"]
    assert not run(duration=61)["blocks"]


def test_timer_clips_midnight_overlap_and_early_completion(client, monkeypatch):
    from evoke.services import daily_progress, study_service
    now = dt.datetime(2025, 4, 2, 0, 10)
    for module in (study_service, daily_progress):
        monkeypatch.setattr(module, "now_dt", lambda: now)
    monkeypatch.setattr(study_service, "now_str", lambda: str(now))
    with db.transaction() as conn:
        conn.executemany("""INSERT INTO focus_sessions
          (title, planned_minutes, started_at, ends_at, status, session_kind)
          VALUES ('test',60,?,?,?,?)""", [
            ("2025-04-01 23:50:00", "2025-04-02 00:50:00", "active", "focus"),
            ("2025-04-01 23:45:00", "2025-04-02 00:02:00", "completed", "focus"),
            ("2025-04-01 22:00:00", "2025-04-01 22:15:00", "completed", "rest_15m"),
        ])
        assert daily_progress._focus_minutes_for_date(conn, "2025-04-01") == 15
        assert daily_progress._focus_minutes_for_date(conn, "2025-04-02") == 10
    result = client.post("/api/study/focus/stop", json={"status": "completed"}).json()
    assert result["session"]["ends_at"] == str(now)
    assert result["session"]["elapsed_seconds"] == 1200
    now += dt.timedelta(hours=2)
    with db.connect() as conn:
        assert daily_progress._focus_minutes_for_date(conn, "2025-04-02") == 10
        assert study_service.build_rpk_state_payload(conn)["e"] == -1


def test_passive_telemetry_is_not_a_missed_plan(client):
    from evoke.services.daily_progress import compute_energy_status
    with db.transaction() as conn:
        for day in ("2025-04-01", "2025-04-02"):
            conn.execute("""INSERT INTO telemetry_events
                (device_id,source,event_type,started_at,ended_at,duration_sec)
                VALUES ('watch','test','health',?,?,0)""", (day+" 09:00:00", day+" 09:00:00"))
        assert compute_energy_status(conn, "2025-04-03")["consecutive_missed_days"] == 0


def test_domain_rule_does_not_match_lookalike_or_embedded_link(client):
    from evoke.services.context_service import classify_mac_app
    from evoke.services.focus_stats import classify_activity_bucket
    cfg = {"distraction_url_blacklist": "x.com", "build_url_keywords": "github.com"}
    for url in ("https://example.org/?redirect=x.com", "https://netflix.com", "https://x.com.example.org"):
        assert classify_mac_app("Chrome", "", cfg, "x.com", url)[0] == "neutral"
    assert classify_mac_app("Chrome", "", cfg, "", "https://mobile.x.com")[0] == "distraction"
    assert classify_activity_bucket("Chrome · example.org", "github.com", "neutral", cfg) == "neutral"
