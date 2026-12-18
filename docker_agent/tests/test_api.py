from __future__ import annotations

from fastapi.testclient import TestClient


def test_static_and_health_endpoints(client: TestClient) -> None:
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert "Person Evoke" in r_index.text
    assert client.get("/static/index.html").text == r_index.text
    for element in ("day-recap", "today-agenda", "task-start", "sleep-week", "tab-settings"):
        assert r_index.text.count(f'id="{element}"') == 1

    r_css = client.get("/static/css/tokens.css")
    assert r_css.status_code == 200
    assert "--bg:" in r_css.text

    r_js = client.get("/static/js/main.js")
    assert r_js.status_code == 200
    assert "switchTab" in r_js.text

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    body = r_health.json()
    assert body["ok"] is True
    assert body["db_ok"] is True
    assert body["auth_configured"] is True


def test_schedule_and_ics_import(client: TestClient) -> None:
    # Create daily routine via unified schedule API
    r_add = client.post(
        "/api/schedule",
        json={
            "kind": "recurring",
            "title": "早间拉伸",
            "time": "08:00",
            "mode": "everyday",
            "sync_alarm": False,
            "sync_calendar": False,
            "enabled": True,
        },
    )
    assert r_add.status_code == 200, r_add.text
    created_id = r_add.json()["item"]["id"]

    # Create calendar event via unified schedule API
    r_cal = client.post(
        "/api/schedule",
        json={
            "kind": "event",
            "title": "项目同步",
            "start_time": "2026-05-01 14:00",
            "event_end_time": "2026-05-01 15:00",
            "sync_calendar": False,
            "enabled": True,
        },
    )
    assert r_cal.status_code == 200, r_cal.text

    # Batch import routines
    r_batch = client.post(
        "/api/ingest",
        json={
            "kind": "schedule",
            "content": "09:30 喝水 | everyday\n16:00 站立活动 | workday",
            "sync_alarm": False,
            "sync_calendar": False,
        },
    )
    assert r_batch.status_code == 200, r_batch.text
    assert r_batch.json()["data"]["imported"] == 2

    # ICS import
    ics_content = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\n"
        "SUMMARY:ICS 测试日程\r\nDTSTART:20260503T100000\r\nDTEND:20260503T110000\r\n"
        "END:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    r_ics = client.post("/api/ingest", json={"kind": "calendar", "content": ics_content, "sync_to_band": False})
    assert r_ics.status_code == 200, r_ics.text
    assert r_ics.json()["data"]["imported"] == 1

    r_list = client.get("/api/schedule")
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    assert len(items) >= 5

    # Update and delete routine
    r_upd = client.put(
        f"/api/schedule/recurring/{created_id}",
        json={"kind": "recurring", "title": "早间拉伸", "time": "08:05", "mode": "everyday", "sync_alarm": False, "enabled": False},
    )
    assert r_upd.status_code == 200, r_upd.text
    r_del = client.delete(f"/api/schedule/recurring/{created_id}")
    assert r_del.status_code == 200, r_del.text


def test_study_places_devices_and_monitor_config(client: TestClient) -> None:
    # Monitor config GET/PUT
    r_cfg = client.get("/api/monitor/config")
    assert r_cfg.status_code == 200
    assert "sedentary_alert_min" in r_cfg.json()["config"]

    r_cfg_put = client.put("/api/monitor/config", json={"sedentary_alert_min": 55, "monitor_enabled": True})
    assert r_cfg_put.status_code == 200
    assert r_cfg_put.json()["config"]["sedentary_alert_min"] == 55

    # Study task CRUD
    r_task = client.post("/api/study/tasks", json={"title": "完成单元测试", "subject": "工程化", "planned_minutes": 45})
    assert r_task.status_code == 200, r_task.text
    task_id = r_task.json()["task"]["id"]
    r_tasks = client.get("/api/study/tasks")
    assert r_tasks.status_code == 200
    assert any(t["id"] == task_id for t in r_tasks.json()["tasks"])
    assert client.put(f"/api/study/tasks/{task_id}", json={"title": "完成单元测试", "status": "completed"}).status_code == 200
    assert client.delete(f"/api/study/tasks/{task_id}").status_code == 200

    # Place rules CRUD
    r_place = client.post("/api/places", json={"router_mac": "AA:b:CC:11:22:33", "label": "实验室"})
    assert r_place.status_code == 200, r_place.text
    assert r_place.json()["router_mac"] == "aa:0b:cc:11:22:33"
    place_id = r_place.json()["places"][0]["id"]
    assert client.get("/api/places").status_code == 200
    assert client.delete(f"/api/places/{place_id}").status_code == 200

    # Timeline, devices, health metrics, logs, mcp config, agent briefing
    for path in (
        "/api/devices",
        "/api/timeline?date=2026-05-01",
        "/api/health/metrics",
        "/api/logs",
        "/api/mcp-config",
        "/api/agent/briefing",
    ):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} failed: {resp.text}"
        assert resp.json()["ok"] is True
