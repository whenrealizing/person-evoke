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
