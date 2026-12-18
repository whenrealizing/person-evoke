"""Online snapshots and non-destructive daily archives. Never restore over the live DB."""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zlib
from contextlib import closing
from pathlib import Path

from evoke.db import db
from evoke.utils import now_dt
from evoke.services.activity_storage import day_bounds


def verify_snapshot(path: Path) -> None:
    # Exercise actual decompression and SQLite recovery in a private scratch directory.
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        restored = Path(tmp) / "restore.db"
        with gzip.open(path, "rb") as src, restored.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        with closing(sqlite3.connect(restored.as_uri() + "?mode=ro", uri=True)) as check:
            if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite backup integrity check failed")
            check.execute("SELECT id FROM telemetry_events LIMIT 1").fetchone()


def snapshot(day: dt.date) -> Path:
    directory = db.path.resolve().parent / "backups"
    directory.mkdir(mode=0o700, exist_ok=True)
    target = directory / f"evoke-{day}.db.gz"
    if target.exists():
        try:
            verify_snapshot(target)
        except (gzip.BadGzipFile, EOFError, zlib.error, sqlite3.DatabaseError, ValueError):
            # Publish a replacement only after validating it independently.
            pass
        else:
            return target
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        raw = Path(tmp) / "snapshot.db"
        packed = Path(tmp) / "snapshot.gz"
        with db.connect() as source, closing(sqlite3.connect(raw)) as dest:
            source.backup(dest, pages=256)
        with raw.open("rb") as src, gzip.open(packed, "wb", compresslevel=5) as dst:
            shutil.copyfileobj(src, dst)
        packed.chmod(0o600)
        verify_snapshot(packed)
        os.replace(packed, target)
    for old in directory.glob("evoke-????-??-??.db.gz"):
        if old.name < f"evoke-{day - dt.timedelta(days=13)}.db.gz":
            old.unlink()
    return target


def archive_day(day: str) -> Path:
    directory = db.path.resolve().parent / "archives"
    directory.mkdir(mode=0o700, exist_ok=True)
    target = directory / f"{dt.date.fromisoformat(day)}.jsonl.gz"
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        packed = Path(tmp) / "events.gz"
        digest = hashlib.sha256()
        with db.connect() as conn, gzip.open(packed, "wb") as dest:
            conn.execute("BEGIN")
            for table, stamp in (("telemetry_events", "started_at"), ("app_activity", "created_at")):
                for row in conn.execute(
                    f"SELECT * FROM {table} WHERE {stamp}>=? AND {stamp}<? ORDER BY {stamp},id",
                    day_bounds(day),
                ):
                    line = (json.dumps([table, dict(row)], ensure_ascii=False) + "\n").encode()
                    digest.update(line)
                    dest.write(line)
        with gzip.open(packed, "rb") as src:
            if hashlib.file_digest(src, "sha256").digest() != digest.digest():
                raise ValueError("Archive verification failed")
        packed.chmod(0o600)
        os.replace(packed, target)
    return target


def maintain_storage() -> None:
    from evoke.services.context_service import rebuild_daily_timeline

    today = now_dt().date()
    snapshot(today)
    with db.connect() as conn:
        days = conn.execute(
            "SELECT day, dirty, archived FROM activity_days WHERE date(day)=day AND day < ? AND (dirty OR (day < ? AND NOT archived)) ORDER BY day LIMIT 32",
            (str(today), str(today - dt.timedelta(days=90))),
        ).fetchall()
        for day, dirty, archived in days:
            if dirty:
                rebuild_daily_timeline(conn, day)
            if not archived and day < str(today - dt.timedelta(days=90)):
                archive_day(day)
                conn.execute("UPDATE activity_days SET archived=1 WHERE day=? AND dirty=0", (day,))
                conn.commit()
