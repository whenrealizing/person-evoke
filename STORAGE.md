# Activity storage and recovery

Mac sampling remains at ten seconds. New samples update a single `mac_run` in
`telemetry_events` while app, page, category, location and foreground state
stay identical. A missed sample, switch or local midnight starts a new run.
Idle runs retain the latest idle reading. Individual polling ticks cannot be
recovered from a run. Historical samples stay untouched. The
`mac_activity_history` view combines legacy `app_activity` and new runs for
Mac-only reports without counting the old dual writes twice.

The timeline reads indexed local-day ranges. SQLite triggers mark affected
dates dirty, including corrections to earlier dates. A refresh recalculates
dirty dates, updates changed segments and daily totals, and reuses clean
dates. Device visibility changes invalidate all dates. Daily totals reference
the device, state and title dictionary in `activity_labels`. The
`activity_trends` view feeds multi-day device totals, which may overlap
between devices. Use timeline wall-clock totals for elapsed time.

## Local backups

With the scheduler enabled, maintenance runs at startup and every six hours.
It creates one SQLite online backup per local day in `data/backups`, retaining
14 calendar days. Each gzip file is decompressed into a private temporary
directory and checked with SQLite integrity_check before publication.
Mount the entire data directory persistently. Backups contain private data
and share the disk failure risk of the source. Copy to encrypted external
storage separately if needed.

After 90 days, daily telemetry and legacy activity rows are exported as
gzip JSON Lines under `data/archives`. Each line is a table name and row.
The decompressed SHA-256 is compared with the source stream. Late arrivals
mark dates for re-export. Each pass processes at most 32 historical dates.
Archives supplement the live database and never remove source records.
They are not full backups.

## Recovery drill

Run from the project root, replacing the date with an available snapshot.
This command writes only inside a disposable container. Inspect the result
before planning a separate recovery to a new database path.

```sh
docker run --rm -i -v "$PWD/data/backups:/snapshots:ro" \
  --entrypoint python3 person-evoke:latest - 2026-12-18 <<'PY'
import datetime, gzip, shutil, sqlite3, sys, tempfile
from pathlib import Path
day = datetime.date.fromisoformat(sys.argv[1])
with tempfile.TemporaryDirectory() as tmp:
    output = Path(tmp) / "recovered.db"
    with gzip.open(f"/snapshots/evoke-{day}.db.gz", "rb") as src, output.open("xb") as dst:
        shutil.copyfileobj(src, dst)
    conn = sqlite3.connect(output.as_uri() + "?mode=ro", uri=True)
    assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    print(conn.execute("SELECT COUNT(*) FROM telemetry_events").fetchone())
    conn.close()
PY
```
