from __future__ import annotations

from fastapi.testclient import TestClient


def test_spa_deep_link_routes_serve_index(client: TestClient) -> None:
    paths = [
        "/",
        "/today",
        "/goals",
        "/schedule",
        "/insights",
        "/insights/health",
        "/insights/workouts",
        "/insights/screen",
        "/insights/compare",
        "/insights/rules",
        "/reviews",
        "/settings",
    ]
    for p in paths:
        resp = client.get(p)
        assert resp.status_code == 200, f"Expected 200 for {p}, got {resp.status_code}"
        assert "Person Evoke" in resp.text


def test_workouts_crud_and_review_bundle(client: TestClient) -> None:
    create_resp = client.post(
        "/api/ingest",
        json={
            "kind": "workout",
            "sport_type": "running",
            "title": "傍晚慢跑",
            "duration_min": 35,
            "calories": 280,
            "distance_m": 5200,
            "steps": 4800,
            "avg_hr": 146,
            "source": "ai_mcp",
            "notes": "配速稳定",
        },
    )
    assert create_resp.status_code == 200
    w = create_resp.json()["data"]["workout"]
    assert w["title"] == "傍晚慢跑"
    assert w["duration_min"] == 35
    wid = w["id"]

    ov_resp = client.get("/api/health/workouts?days=7")
    assert ov_resp.status_code == 200
    ov = ov_resp.json()
    assert ov["ok"] is True
    assert ov["total_workouts"] >= 1
    assert ov["today"]["steps"] >= 4800
    assert ov["today"]["calories"] >= 280
    assert len(ov["daily_series"]) == 7

    bundle_resp = client.get("/api/review/bundle?days=7")
    assert bundle_resp.status_code == 200
    bundle = bundle_resp.json()
    assert "workouts" in bundle
    assert bundle["workouts"]["today"]["steps"] >= 4800

    del_resp = client.delete(f"/api/health/workouts/{wid}")
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted_id"] == wid


def test_insights_rhythm_correlation_endpoint(client: TestClient) -> None:
    resp = client.get("/api/insights/rhythm")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert len(data["hours"]) == 24
    assert len(data["insights"]) == 3
