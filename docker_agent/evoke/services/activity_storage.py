"""Mac ingestion and disposable, date-partitioned timeline projections."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections import defaultdict

from evoke.schemas.context import IngestEventItem
from evoke.services.telemetry_storage import write_event


def day_bounds(day: str) -> tuple[str, str]:
    return day, (dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat()


def record_mac_sample(conn: sqlite3.Connection, end: dt.datetime, event: str, name: str,
                      bundle: str, category: str, location: str, detail: str, payload: dict) -> None:
    """Extend only a contiguous run with identical attribution, splitting at midnight."""
    end = end.replace(microsecond=0)
    start = end - dt.timedelta(seconds=10)
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    while start < end:
        stop = min(end, dt.datetime.combine(start.date() + dt.timedelta(days=1), dt.time()))
        previous = conn.execute(
            """SELECT * FROM telemetry_events WHERE device_id='mac-local' AND source='mac_run'
               ORDER BY started_at DESC, id DESC LIMIT 1"""
        ).fetchone()
        if previous:
            last = dt.datetime.fromisoformat(previous["ended_at"])
            if last >= stop:
                start = stop
                continue
            start = max(start, last)
            same = (previous["event_type"], previous["app_name"], previous["bundle_id"],
                    previous["category"], previous["location_label"]) == (event, name, bundle, category, location)
            if (same and last == start and previous["started_at"][:10] == str(start.date())
                    and (event != "app_usage" or (previous["detail"] == detail and previous["payload_json"] == data))):
                conn.execute(
                    """UPDATE telemetry_events SET ended_at=?, duration_sec=duration_sec+?, detail=?, payload_json=?
                       WHERE id=?""", (str(stop), int((stop-start).total_seconds()), detail, data, previous["id"]),
                )
                start = stop
                continue
        write_event(conn, IngestEventItem(
            event_id=f"run_{start}", device_id="mac-local", source="mac_run", event_type=event,
            app_name=name, bundle_id=bundle, category=category, location_label=location,
            started_at=str(start), ended_at=str(stop), duration_sec=int((stop-start).total_seconds()),
            detail=detail, payload=payload,
        ), conflict="strict")
        start = stop


def cached_segments(conn, day):
    status = conn.execute("SELECT filtered FROM activity_days WHERE day=? AND dirty=0", (day,)).fetchone()
    if status is None:
        return None
    rows = []
    for row in conn.execute("SELECT * FROM activity_segments WHERE date_str=? ORDER BY started_at,ended_at,id", (day,)):
        item = dict(row)
        item["meta"] = json.loads(item.pop("meta_json"))
        rows.append(item)
    return rows, status[0]


def save_segments(conn, day, segments, filtered):
    # Keep unchanged segment IDs and avoid rewriting the entire day on each poll.
    existing = defaultdict(list)
    columns = "started_at,ended_at,duration_sec,primary_device,state,title,detail,location_label,meta_json"
    for row in conn.execute(f"SELECT id,{columns} FROM activity_segments WHERE date_str=?", (day,)):
        existing[tuple(row)[1:]].append(row[0])
    totals = defaultdict(int)
    for seg in segments:
        values = tuple(seg[k] for k in columns.split(",")[:-1]) + (json.dumps(seg["meta"], ensure_ascii=False),)
        if existing[values]:
            existing[values].pop()
        else:
            conn.execute(f"INSERT INTO activity_segments(date_str,{columns}) VALUES (?,?,?,?,?,?,?,?,?,?)", (day, *values))
        totals[seg["primary_device"], seg["state"], seg["title"]] += seg["duration_sec"]
    conn.executemany("DELETE FROM activity_segments WHERE id=?", ((i,) for ids in existing.values() for i in ids))
    old = {
        (r["device"], r["state"], r["title"]): (r["label_id"], r["seconds"])
        for r in conn.execute("""SELECT l.device, l.state, l.title, d.label_id, d.seconds
            FROM activity_daily d JOIN activity_labels l ON d.label_id=l.id WHERE d.day=?""", (day,))
    }
    for (device, state, title), seconds in totals.items():
        previous = old.pop((device, state, title), None)
        if previous is not None:
            if previous[1] != seconds:
                conn.execute("UPDATE activity_daily SET seconds=? WHERE day=? AND label_id=?", (seconds, day, previous[0]))
            continue
        conn.execute("INSERT OR IGNORE INTO activity_labels(device,state,title) VALUES (?,?,?)", (device,state,title))
        conn.execute("""INSERT INTO activity_daily(day,label_id,seconds)
                        SELECT ?,id,? FROM activity_labels WHERE device=? AND state=? AND title=?""",
                     (day, seconds, device, state, title))
    conn.executemany("DELETE FROM activity_daily WHERE day=? AND label_id=?", ((day, key) for key, _ in old.values()))
    conn.execute("""INSERT INTO activity_days(day,dirty,filtered) VALUES (?,0,?)
                    ON CONFLICT(day) DO UPDATE SET dirty=0,filtered=excluded.filtered""", (day,filtered))
