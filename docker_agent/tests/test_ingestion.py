import datetime as dt
import sqlite3
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from evoke.db import db
from evoke.schemas.ingestion import HealthFiles, Snapshot
from evoke.services import ingestion, scheduler
from evoke.services.band_manager import band_manager
from evoke.services.ingestion import host
from evoke.state import app_state, event_bus


def test_batch_deduplication_and_defaults(client):
    event = {"event_id": "  e1 ", "duration_sec": -3, "started_at": "2026-01-02 09:00:00"}
    batch = {"events": [event, event, {**event, "event_id": ""}]}
    assert client.post("/api/ingest", json={"kind": "events", **batch}).json()["data"] == {
        "ok": True, "inserted": 2, "skipped": 1, "total": 3,
    }
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM telemetry_events ORDER BY id").fetchall()
        assert [r["event_id"] for r in rows] == ["e1", None]
        assert all(r["ended_at"] == event["started_at"] and r["duration_sec"] == 0 for r in rows)


@pytest.fixture
def bridge(monkeypatch):
    fake = AsyncMock()
    fake.__aenter__.return_value = fake
    monkeypatch.setattr(host, "BridgeClient", lambda: fake)
    for key in ("current_mac_app", "current_host_context", "cached_apple_shared"):
        monkeypatch.setattr(app_state, key, {})
    monkeypatch.setattr(app_state, "window_switch_ts", deque())
    monkeypatch.setattr(app_state, "last_apple_shared_sync_at", None)
    return fake


async def test_apple_cumulative_updates_and_mac_privacy(client, bridge):
    now = dt.datetime(2026, 1, 2, 12)
    bridge.get_host_context.return_value = {
        "ok": True, "app_name": "Editor", "window_title": "private title", "hostname": "Office",
    }
    item = {"device_id": "phone", "platform": "ios", "bundle_id": "org.example.reader",
            "first_at": "2026-01-02 10:00:00", "last_at": "2026-01-02 10:01:00", "duration_sec": 60}
    shared = {"ok": True, "fda_granted": True, "screen_time_today": [item, {**item, "device_name": "Office"}]}
    bridge.get_apple_shared_status.return_value = shared
    assert await host.collect_mac(now, {"mac_monitor_enabled": False}) is None
    bridge.get_host_context.assert_not_called()
    sample = await host.collect_mac(now, {})
    await scheduler.job_apple_poll()
    assert sample.app["window_title"] == "private title"
    bridge.get_apple_shared_status.return_value = {**shared, "screen_time_today": [{**item, "duration_sec": 90}]}
    assert client.post("/api/ingest", json={"kind": "apple"}).json()["data"]["fda_granted"]
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM telemetry_events ORDER BY id").fetchall()
        assert len(rows) == 2
        assert "private title" not in str(dict(rows[0]))
        assert rows[1]["duration_sec"] == 90
    assert client.get("/api/activity/summary").json()["current_app"]["app_name"] == "Editor"


async def test_failed_apple_batch_keeps_mac_and_rolls_back_apple(client, bridge):
    bridge.get_host_context.return_value = {"ok": True, "app_name": "Editor"}
    item = {"device_id": "phone", "bundle_id": "org.example.app", "duration_sec": 80}
    bridge.get_apple_shared_status.return_value = {
        "ok": True, "fda_granted": True, "screen_time_today": [item, {**item, "duration_sec": "bad"}],
    }
    await scheduler.job_apple_poll()
    result = client.post("/api/ingest", json={"kind": "mac"}).json()
    assert result["data"]["app"]["app_name"] == "Editor"
    with db.connect() as conn:
        assert [r[0] for r in conn.execute("SELECT source FROM telemetry_events")] == ["mac_run"]
        assert not conn.execute("SELECT 1 FROM devices WHERE device_id LIKE 'apple-%'").fetchone()
    assert not app_state.cached_apple_shared


@pytest.fixture
def band(monkeypatch):
    fake = AsyncMock()
    fake.get_battery.return_value = {"level_percent": 80}
    fake.get_realtime_stats.return_value = {"heart_rate_bpm": 75}

    async def run(fn):
        return await fn(fake)

    monkeypatch.setattr(band_manager, "run", run)
    return fake


async def test_snapshot_modes_publish_after_commit(client, band, monkeypatch):
    events = []

    def notify(name, payload):
        with db.connect() as conn:
            assert conn.execute("SELECT 1 FROM health_snapshots WHERE id=?", (payload["id"],)).fetchone()
        events.append(name)

    monkeypatch.setattr(event_bus, "broadcast", notify)
    result = client.post("/api/ingest", json={"kind": "snapshot", "wait": 3}).json()
    assert result["kind"] == "snapshot" and result["data"]["snapshot"]["battery_percent"] == 80
    band.get_realtime_stats.assert_awaited_once_with(wait_sec=3)
    assert client.post("/api/ingest", json={"kind": "snapshot", "monitor": True}).json()["data"]["alerts_triggered"] == []
    assert not events
    await ingestion.execute(Snapshot(monitor=True), origin="agent_supervisor")
    assert events == ["snapshot_saved"]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM telemetry_events WHERE source='band_ble'").fetchone()[0] == 3


async def test_failed_snapshot_rolls_back_all_tables(client, band, monkeypatch):
    with db.transaction() as conn:
        conn.execute("""CREATE TRIGGER stop_insert BEFORE INSERT ON telemetry_events
                        BEGIN SELECT RAISE(ABORT, 'test rollback'); END""")
    monkeypatch.setattr(event_bus, "broadcast", lambda *_: pytest.fail("premature broadcast"))
    with pytest.raises(sqlite3.IntegrityError, match="test rollback"):
        await ingestion.execute(Snapshot(monitor=True), origin="agent_supervisor")
    with db.connect() as conn:
        for table in ("health_metrics", "health_snapshots", "devices", "telemetry_events"):
            assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()


async def test_file_sync_manual_and_scheduled(client, band, monkeypatch):
    events = []
    monkeypatch.setattr(event_bus, "broadcast", lambda name, data: events.append(name))
    band.sync_health_files.return_value = {"sleep_sessions": [
        {"bed_ts": 1700000000, "wakeup_ts": 1700028800, "total_minutes": 480},
    ]}
    result = client.post("/api/ingest", json={"kind": "health_files", "max_files": 60}).json()["data"]
    assert result["sync"]["sleep_count"] == result["saved"]["sleep_sessions_saved"] == 1
    band.sync_health_files.assert_awaited_once_with(include_past=True, max_files=60, keep_on_device=True)
    await ingestion.execute(HealthFiles(include_past=False, max_files=8), origin="agent_supervisor")
    assert events == ["health_synced", "health_synced", "workbench_update"]
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM sleep_sessions").fetchone()[0] == 1


def test_invalid_replacement_keeps_routines(client):
    url = "/api/ingest"
    assert client.post(url, json={"kind": "schedule", "content": "09:30 喝水 | everyday"}).json()["data"]["imported"] == 1
    assert client.post(url, json={"kind": "schedule", "content": "", "replace_existing": True}).status_code == 400
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM routines").fetchone()[0] == 1


def test_telemetry_writes_have_one_owner():
    root = Path(__file__).resolve().parents[1] / "evoke"
    for path in root.rglob("*.py"):
        if path == root / "services" / "telemetry_storage.py":
            continue
        sql = " ".join(path.read_text().upper().split())
        assert "INTO TELEMETRY_EVENTS" not in sql, path
        assert "INTO DEVICES " not in sql, path


def test_ingest_contract_and_removed_routes(client, band):
    paths = client.get("/openapi.json").json()["paths"]
    schema = paths["/api/ingest"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    assert schema["discriminator"]["propertyName"] == "kind"
    assert set(schema["discriminator"]["mapping"]) == {
        "mac", "snapshot", "health_files", "band_state", "events", "apple", "workout",
        "weather", "weather_location", "calendar", "schedule", "alarms",
    }
    for route in ("band/stats", "band/sync-all", "band/health/sync", "monitor/collect",
                  "apple/shared-status", "ingest/events", "routines/import", "calendar/import-ics",
                  "schedule/batch", "band/alarms/import", "band/weather/sync", "band/weather/auto-locate"):
        assert "/api/" + route not in paths
    assert "post" not in paths["/api/health/workouts"]
    for body in ({}, {"kind": "unregistered"}, {"kind": "snapshot", "origin": "agent_supervisor"},
                 {"kind": "health_files", "max_files": 99}, {"kind": "events", "wait": 3}):
        assert client.post("/api/ingest", json=body).status_code == 422
    band.get_battery.assert_not_called()
    band.sync_health_files.assert_not_called()


async def test_mcp_ingestion_uses_web_only(client, monkeypatch):
    from evoke import mcp_server
    web = AsyncMock(return_value={"ok": True, "data": {"stats": {"steps": 123}}})
    monkeypatch.setattr(mcp_server, "_web_request", web)
    assert await mcp_server.band_get_realtime_stats(4) == {"steps": 123}
    web.assert_awaited_once_with("POST", "/api/ingest", payload={"kind": "snapshot", "wait": 4}, timeout=29)


async def test_supervision_only_nudges_sustained_distraction(client, bridge, monkeypatch):
    from evoke.services import mac_supervision as supervisor

    now = dt.datetime(2026, 1, 2, 12)
    monkeypatch.setattr(supervisor, "now_dt", lambda: now)
    for key in ("last_supervision_at", "rest_until", "last_sse_app_push"):
        monkeypatch.setattr(app_state, key, None)
    for key in ("active_desk_streak_sec", "distraction_streak_sec", "continuous_work_sec"):
        monkeypatch.setattr(app_state, key, 0)
    app = {"status": "active", "category": "focus", "display_label": "Editor"}
    sample = {"app": app, "changed": False, "title_changed": False}
    collect = AsyncMock(return_value=sample)
    monkeypatch.setattr(ingestion, "execute", collect)
    await supervisor.supervise_mac()
    assert app_state.active_desk_streak_sec == 0
    for category, expected in [("neutral", 0), ("distraction", 10), ("distraction", 20)]:
        now += dt.timedelta(seconds=10)
        app["category"] = category
        await supervisor.supervise_mac()
        assert app_state.active_desk_streak_sec == expected
    now += dt.timedelta(minutes=5)
    await supervisor.supervise_mac()
    assert app_state.active_desk_streak_sec == 10
    collect.return_value = {"app": None}
    await supervisor.supervise_mac()
    assert app_state.active_desk_streak_sec == 0


async def test_research_snooze_only_matches_exact_site_and_never_grants_focus(client, bridge, monkeypatch):
    monkeypatch.setattr(app_state, "temp_whitelist", {})
    app_state.add_temp_whitelist("x.com")
    cfg = {"distraction_url_blacklist": "x.com,otherx.com"}
    for offset, site, expected in [(0, "x.com", "neutral"), (10, "otherx.com", "distraction")]:
        bridge.get_host_context.return_value = {
            "ok": True, "app_name": "Chrome", "tab_url": "https://" + site,
        }
        sample = await host.collect_mac(dt.datetime(2026, 1, 2, 12, 0, offset), cfg)
        assert sample.app["category"] == expected
    assert app_state.window_switches_last_10m() == 1
