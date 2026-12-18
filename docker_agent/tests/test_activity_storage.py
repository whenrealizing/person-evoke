import datetime as dt
import gzip
import json

import pytest

from evoke.db import db
from evoke.services.activity_storage import day_bounds, record_mac_sample
from evoke.services.context_service import rebuild_daily_timeline
from evoke.services.storage_maintenance import maintain_storage, snapshot, verify_snapshot


def sample(conn, end, name="每日英语听力", detail=""):
    record_mac_sample(conn, dt.datetime.fromisoformat(end), "app_usage", name, "test", "focus", "home", detail, {})


def test_compaction_preserves_boundaries_and_legacy_totals(client):
    with db.transaction() as conn:
        conn.execute("INSERT INTO app_activity(created_at,app_name) VALUES ('2024-01-01 07:00:00','legacy')")
        for sec in (10, 20, 20, 30, 50):
            sample(conn, f"2024-01-01 08:00:{sec}")
        sample(conn, "2024-01-01 08:01:00", detail="lesson 2")
        sample(conn, "2024-01-01 08:01:10", "Browser")
        assert [r[0] for r in conn.execute("SELECT duration_sec FROM telemetry_events ORDER BY id")] == [30,10,10,10]
        assert conn.execute("SELECT COUNT(*) FROM app_activity").fetchone()[0] == 1
        assert conn.execute("SELECT SUM(duration_sec) FROM mac_activity_history").fetchone()[0] == 70
        sample(conn, "2024-01-02 00:00:04")
        for day, total in (("2024-01-01", 76), ("2024-01-02", 4)):
            assert conn.execute("SELECT SUM(duration_sec) FROM mac_activity_history WHERE created_at>=? AND created_at<?",
                                day_bounds(day)).fetchone()[0] == total


def test_cache_invalidation_and_incremental_segments(client):
    day = "2024-01-01"
    with db.transaction() as conn:
        sample(conn, day+" 08:00:10")
    with db.connect() as conn:
        original = rebuild_daily_timeline(conn, day)
        changes = conn.total_changes
        assert rebuild_daily_timeline(conn, day) == original
        assert conn.total_changes == changes
        first = conn.execute("SELECT id FROM activity_segments").fetchone()[0]
        sample(conn, day+" 08:01:10", "Second")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM activity_trends").fetchone()[0] == 0
        assert rebuild_daily_timeline(conn, day)["segment_count"] == 2
        assert conn.execute("SELECT MIN(id) FROM activity_segments").fetchone()[0] == first
        assert conn.execute("SELECT SUM(duration_sec) FROM activity_trends").fetchone()[0] == 20
        conn.execute("DELETE FROM telemetry_events WHERE app_name='Second'")
        conn.commit()
    assert client.get("/api/timeline?date="+day+"&rebuild=false").json()["segment_count"] == 1


def test_verified_snapshot_archive_and_late_arrival(client, temp_db_path):
    with db.transaction() as conn:
        sample(conn, "2020-01-01 10:00:00")
    maintain_storage()
    backup, = (temp_db_path.parent / "backups").glob("*.gz")
    verify_snapshot(backup)
    archive = temp_db_path.parent / "archives/2020-01-01.jsonl.gz"
    assert json.loads(gzip.decompress(archive.read_bytes()))[1]["duration_sec"] == 10
    with db.transaction() as conn:
        sample(conn, "2020-01-01 10:00:10")
    maintain_storage()
    assert json.loads(gzip.decompress(archive.read_bytes()))[1]["duration_sec"] == 20
    backup.write_bytes(b"broken")
    with pytest.raises(gzip.BadGzipFile):
        verify_snapshot(backup)
    verify_snapshot(snapshot(dt.date.fromisoformat(backup.name[6:16])))
    with db.connect() as conn:
        assert conn.execute("SELECT duration_sec FROM telemetry_events").fetchone()[0] == 20


def test_range_search_uses_indexes_and_init_is_idempotent(client):
    db.init_db()
    with db.connect() as conn:
        for table, col in (("telemetry_events","started_at"), ("app_activity","created_at"), ("health_snapshots","created_at")):
            plan = conn.execute(f"EXPLAIN QUERY PLAN SELECT * FROM {table} WHERE {col}>=? AND {col}<?",
                                day_bounds("2024-01-01")).fetchall()
            assert "SEARCH" in plan[0][3]
