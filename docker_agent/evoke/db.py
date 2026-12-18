from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

from evoke.config import DEFAULT_MONITOR_CONFIG, LEGACY_STUDY_APPS, get_settings
from evoke.utils import now_str

_IOS_NOISE_PREFIXES = (
    "com.apple.springboard",
    "com.apple.frontboard.",
)
_IOS_NOISE_EXACT = {
    "com.apple.springboard",
    "com.apple.control-center",
    "com.apple.sleeplockscreen",
    "com.apple.screenshotservicesservice",
    "com.apple.clipviewservice",
    "com.apple.coversheet",
    "com.apple.cover-sheet",
    "com.apple.spotlight",
    "com.apple.siri",
    "com.apple.loginwindow",
    "com.apple.screensaver",
}
_IGNORED_SYSTEM_NAMES = {
    "notification",
    "app-library",
    "app-library-open-pod",
    "control-center",
    "today-view",
    "scroll",
    "touch",
    "lockbutton",
    "lifttowake",
    "sleeplockscreen",
    "clipviewservice",
    "screenshotservicesservice",
}


def is_ios_system_noise(bundle_id: str, app_name: str = "") -> bool:
    bid = (bundle_id or "").strip().lower()
    an = (app_name or "").strip().lower()
    if bid:
        if bid in _IOS_NOISE_EXACT or bid.startswith(_IOS_NOISE_PREFIXES):
            return True
        if any(bid.startswith(x + ".") for x in _IOS_NOISE_EXACT):
            return True
    if an in _IGNORED_SYSTEM_NAMES and (not bid or bid.startswith("com.apple.")):
        return True
    return False


def purge_noisy_apple_telemetry(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        "SELECT id, bundle_id, app_name FROM telemetry_events WHERE device_id LIKE 'apple-%'"
    ).fetchall()
    bad_ids = [
        r["id"]
        for r in rows
        if is_ios_system_noise(str(r["bundle_id"] or ""), str(r["app_name"] or ""))
    ]
    deleted = 0
    if bad_ids:
        for i in range(0, len(bad_ids), 200):
            chunk = bad_ids[i : i + 200]
            placeholders = ",".join("?" for _ in chunk)
            cur = conn.execute(f"DELETE FROM telemetry_events WHERE id IN ({placeholders})", chunk)
            deleted += cur.rowcount

    apple_devs = conn.execute("SELECT device_id FROM devices WHERE device_id LIKE 'apple-%'").fetchall()
    for d in apple_devs:
        dev_id = d["device_id"]
        max_row = conn.execute(
            "SELECT MAX(ended_at) AS max_end FROM telemetry_events WHERE device_id = ? AND event_type != 'health'",
            (dev_id,),
        ).fetchone()
        real_last = str(max_row["max_end"] or "") if max_row else ""
        conn.execute(
            "UPDATE devices SET last_seen_at = ? WHERE device_id = ?",
            (real_last, dev_id),
        )
    return deleted


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS routines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'everyday',
    vibrate INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_fired_date TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS action_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    all_day INTEGER NOT NULL DEFAULT 0,
    notify_minutes_before INTEGER NOT NULL DEFAULT 10,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS health_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    battery_percent INTEGER,
    charging INTEGER,
    steps INTEGER,
    calories INTEGER,
    heart_rate_bpm INTEGER,
    standing_hours INTEGER
);
CREATE TABLE IF NOT EXISTS study_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '通用学习',
    planned_minutes INTEGER NOT NULL DEFAULT 45,
    scheduled_time TEXT NOT NULL DEFAULT '',
    deadline TEXT NOT NULL DEFAULT '',
    strictness TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL DEFAULT 'pending',
    overdue_alerted INTEGER NOT NULL DEFAULT 0,
    completed_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS focus_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    title TEXT NOT NULL,
    planned_minutes INTEGER NOT NULL,
    checkin_interval_min INTEGER NOT NULL DEFAULT 25,
    grace_minutes INTEGER NOT NULL DEFAULT 3,
    strictness TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL DEFAULT 'active',
    started_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    next_checkin_at TEXT NOT NULL DEFAULT '',
    checkin_pending_since TEXT NOT NULL DEFAULT '',
    last_checkin_at TEXT NOT NULL DEFAULT '',
    missed_checkins INTEGER NOT NULL DEFAULT 0,
    alert_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS supervisor_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS app_activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    app_name TEXT NOT NULL,
    bundle_id TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'neutral',
    duration_sec INTEGER NOT NULL DEFAULT 10
);
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    device_type TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'offline',
    location_label TEXT NOT NULL DEFAULT '',
    router_mac TEXT NOT NULL DEFAULT '',
    battery_percent INTEGER,
    last_seen_at TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS place_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    router_mac TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telemetry_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE,
    device_id TEXT NOT NULL,
    source TEXT NOT NULL,
    event_type TEXT NOT NULL,
    app_name TEXT NOT NULL DEFAULT '',
    bundle_id TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'neutral',
    location_label TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    duration_sec INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_telemetry_started ON telemetry_events(started_at);
CREATE INDEX IF NOT EXISTS idx_telemetry_device_started ON telemetry_events(device_id, started_at);
CREATE TABLE IF NOT EXISTS activity_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date_str TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    duration_sec INTEGER NOT NULL,
    primary_device TEXT NOT NULL,
    state TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    location_label TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 1.0,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_segments_date ON activity_segments(date_str, started_at);
CREATE TABLE IF NOT EXISTS health_metrics (
    ts INTEGER NOT NULL,
    recorded_at TEXT NOT NULL,
    metric_type TEXT NOT NULL,
    value REAL NOT NULL,
    source TEXT NOT NULL,
    PRIMARY KEY (ts, metric_type, source)
);
CREATE INDEX IF NOT EXISTS idx_health_metrics_type_ts ON health_metrics(metric_type, ts DESC);
CREATE TABLE IF NOT EXISTS sleep_sessions (
    bed_ts INTEGER PRIMARY KEY,
    bed_at TEXT NOT NULL,
    wakeup_ts INTEGER NOT NULL,
    wakeup_at TEXT NOT NULL,
    total_minutes INTEGER NOT NULL,
    deep_minutes INTEGER NOT NULL DEFAULT 0,
    light_minutes INTEGER NOT NULL DEFAULT 0,
    rem_minutes INTEGER NOT NULL DEFAULT 0,
    awake_minutes INTEGER NOT NULL DEFAULT 0,
    sleep_quality INTEGER,
    avg_hr INTEGER,
    avg_spo2 INTEGER,
    min_spo2 INTEGER,
    avg_respiratory_rate REAL,
    stages_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goals_projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'monthly',
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    worst_case_warning TEXT NOT NULL DEFAULT '',
    parent_id INTEGER,
    status TEXT NOT NULL DEFAULT 'active',
    target_date TEXT NOT NULL DEFAULT '',
    progress_pct INTEGER NOT NULL DEFAULT 0,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS project_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    log_date TEXT NOT NULL,
    progress_type TEXT NOT NULL DEFAULT 'internal_build',
    title TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    release_url TEXT NOT NULL DEFAULT '',
    feedback_due_at TEXT NOT NULL DEFAULT '',
    external_feedback TEXT NOT NULL DEFAULT '',
    feedback_recorded_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_project_logs_proj_date ON project_logs(project_id, log_date);
CREATE INDEX IF NOT EXISTS idx_project_logs_type_date ON project_logs(progress_type, log_date);
CREATE TABLE IF NOT EXISTS focus_experiments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    metric TEXT NOT NULL,
    enrolled TEXT NOT NULL,
    stopped TEXT,
    UNIQUE(metric, enrolled)
);
CREATE TABLE IF NOT EXISTS daily_reviews (
    review_date TEXT PRIMARY KEY,
    energy_score INTEGER,
    energy_level TEXT NOT NULL DEFAULT 'normal',
    day_mode TEXT NOT NULL DEFAULT 'normal',
    wakeup_at TEXT NOT NULL DEFAULT '',
    sleep_minutes INTEGER,
    core_focus_minutes REAL NOT NULL DEFAULT 0,
    summary_md TEXT NOT NULL DEFAULT '',
    health_analysis TEXT NOT NULL DEFAULT '',
    learning_analysis TEXT NOT NULL DEFAULT '',
    output_analysis TEXT NOT NULL DEFAULT '',
    suggestions_json TEXT NOT NULL DEFAULT '[]',
    qa_json TEXT NOT NULL DEFAULT '[]',
    next_first_step TEXT NOT NULL DEFAULT '',
    next_core_task TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'manual',
    review_date TEXT NOT NULL DEFAULT '',
    converted_project_id INTEGER,
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS intervention_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    trigger_type TEXT NOT NULL,
    strategy TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    energy_score INTEGER,
    energy_level TEXT NOT NULL DEFAULT 'normal',
    user_choice TEXT NOT NULL DEFAULT '',
    choice_at TEXT NOT NULL DEFAULT '',
    evaluated_at TEXT NOT NULL DEFAULT '',
    effective_focus INTEGER,
    meta_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_intervention_created ON intervention_logs(created_at);
CREATE TABLE IF NOT EXISTS workouts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL DEFAULT '',
    duration_min INTEGER NOT NULL DEFAULT 0,
    sport_type TEXT NOT NULL DEFAULT 'walking',
    title TEXT NOT NULL DEFAULT '',
    calories INTEGER NOT NULL DEFAULT 0,
    distance_m INTEGER NOT NULL DEFAULT 0,
    steps INTEGER NOT NULL DEFAULT 0,
    avg_hr INTEGER,
    max_hr INTEGER,
    source TEXT NOT NULL DEFAULT 'band_auto',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_workouts_started ON workouts(started_at DESC);
"""

_MIGRATIONS: Dict[str, tuple[str, ...]] = {
    "health_snapshots": (
        "spo2_percent INTEGER",
        "stress_score INTEGER",
        "sleep_minutes INTEGER",
    ),
    "devices": (
        "alias TEXT NOT NULL DEFAULT ''",
        "custom_type TEXT NOT NULL DEFAULT ''",
        "hidden INTEGER NOT NULL DEFAULT 0",
    ),
    "routines": (
        "end_time TEXT NOT NULL DEFAULT ''",
        "week_days INTEGER NOT NULL DEFAULT 0",
        "sync_calendar INTEGER NOT NULL DEFAULT 1",
        "sync_alarm INTEGER NOT NULL DEFAULT 0",
        "band_alarm_id INTEGER",
        "push_notify INTEGER NOT NULL DEFAULT 1",
        "notify_minutes_before INTEGER NOT NULL DEFAULT 5",
    ),
    "calendar_events": (
        "sync_calendar INTEGER NOT NULL DEFAULT 1",
        "sync_alarm INTEGER NOT NULL DEFAULT 0",
        "band_alarm_id INTEGER",
        "push_notify INTEGER NOT NULL DEFAULT 0",
        "vibrate INTEGER NOT NULL DEFAULT 0",
        "last_fired_date TEXT NOT NULL DEFAULT ''",
    ),
    "study_tasks": (
        "project_id INTEGER",
        "priority_tier TEXT NOT NULL DEFAULT 'normal'",
        "task_kind TEXT NOT NULL DEFAULT 'general'",
        "first_step_8m TEXT NOT NULL DEFAULT ''",
        "is_recovery INTEGER NOT NULL DEFAULT 0",
        "scheduled_date TEXT NOT NULL DEFAULT ''",
    ),
    "focus_sessions": (
        "session_kind TEXT NOT NULL DEFAULT 'focus'",
        "project_id INTEGER",
        "deliverable TEXT NOT NULL DEFAULT ''",
    ),
}


_STORAGE_SQL = """
CREATE INDEX IF NOT EXISTS idx_app_created ON app_activity(created_at);
CREATE INDEX IF NOT EXISTS idx_snapshot_created ON health_snapshots(created_at);
CREATE INDEX IF NOT EXISTS idx_focus_start ON focus_sessions(started_at);
CREATE INDEX IF NOT EXISTS idx_focus_end ON focus_sessions(ends_at);
CREATE INDEX IF NOT EXISTS idx_usage_end ON telemetry_events(ended_at) WHERE event_type='app_usage';
CREATE INDEX IF NOT EXISTS idx_mac_runs ON telemetry_events(device_id,started_at) WHERE source='mac_run';
CREATE VIEW IF NOT EXISTS mac_activity_history AS
    SELECT created_at,app_name,category,duration_sec FROM app_activity
    UNION ALL
    SELECT started_at,app_name,category,duration_sec FROM telemetry_events
    WHERE device_id='mac-local' AND source='mac_run' AND event_type='app_usage';
CREATE TABLE IF NOT EXISTS activity_days (
    day TEXT PRIMARY KEY, dirty INTEGER NOT NULL DEFAULT 1, filtered INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS activity_labels (
    id INTEGER PRIMARY KEY, device TEXT NOT NULL, state TEXT NOT NULL, title TEXT NOT NULL,
    UNIQUE(device,state,title)
);
CREATE TABLE IF NOT EXISTS activity_daily (
    day TEXT NOT NULL, label_id INTEGER NOT NULL, seconds INTEGER NOT NULL, PRIMARY KEY(day,label_id)
) WITHOUT ROWID;
CREATE VIEW IF NOT EXISTS activity_trends AS
    SELECT d.day, l.device AS primary_device, l.title, l.state, d.seconds AS duration_sec
    FROM activity_daily d JOIN activity_labels l ON d.label_id=l.id
    JOIN activity_days a ON a.day=d.day WHERE a.dirty=0;
CREATE TRIGGER IF NOT EXISTS invalidate_visibility AFTER UPDATE OF hidden ON devices
WHEN OLD.hidden IS NOT NEW.hidden BEGIN UPDATE activity_days SET dirty=1; END;
"""


def _init_activity_storage(conn: sqlite3.Connection) -> None:
    first = not conn.execute("SELECT 1 FROM sqlite_master WHERE name='activity_days'").fetchone()
    conn.executescript("BEGIN IMMEDIATE;\n" + _STORAGE_SQL)
    # Invalidation shares the writer's transaction, including late Apple imports and corrections.
    for table, columns in (("telemetry_events", ("started_at",)), ("app_activity", ("created_at",)),
                           ("health_snapshots", ("created_at",)), ("focus_sessions", ("started_at", "ends_at"))):
        for op, refs in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD", "NEW"))):
            values = ",".join(f"(substr({ref}.{col},1,10))" for ref in refs for col in columns)
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS dirty_{table}_{op} AFTER {op} ON {table}
                BEGIN INSERT INTO activity_days(day) VALUES {values}
                ON CONFLICT(day) DO UPDATE SET dirty=1,archived=0; END""")
    if first:
        conn.execute("""INSERT OR IGNORE INTO activity_days(day)
            SELECT substr(started_at,1,10) FROM telemetry_events
            UNION SELECT substr(created_at,1,10) FROM app_activity
            UNION SELECT date_str FROM activity_segments""")
    conn.commit()


class Database:
    """SQLite database manager with WAL mode, busy timeout, and context helpers."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._explicit_path = Path(db_path) if db_path is not None else None

    @property
    def path(self) -> Path:
        if self._explicit_path is not None:
            return self._explicit_path
        return get_settings().db_path

    def set_path(self, db_path: Optional[Path]) -> None:
        self._explicit_path = Path(db_path) if db_path is not None else None

    def open_raw(self) -> sqlite3.Connection:
        p = self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(p), check_same_thread=False, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    @contextlib.contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = self.open_raw()
        try:
            yield conn
        finally:
            conn.close()

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.open_raw()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        with self.connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            for table, cols in _MIGRATIONS.items():
                for col_def in cols:
                    with contextlib.suppress(sqlite3.OperationalError):
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_def}")
            _init_activity_storage(conn)
            purge_noisy_apple_telemetry(conn)
            for k, v in DEFAULT_MONITOR_CONFIG.items():
                conn.execute(
                    "INSERT OR IGNORE INTO supervisor_config (key, value) VALUES (?, ?)",
                    (k, json.dumps(v)),
                )
            conn.commit()

    def log_action(self, source: str, action: str, status: str, detail: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO action_logs (created_at, source, action, status, detail) VALUES (?, ?, ?, ?, ?)",
                (now_str(), source, action, status, detail[:500]),
            )

    @staticmethod
    def get_monitor_config(conn: sqlite3.Connection) -> Dict[str, Any]:
        cfg = dict(DEFAULT_MONITOR_CONFIG)
        rows = conn.execute("SELECT key, value FROM supervisor_config").fetchall()
        for r in rows:
            if r["key"] in cfg:
                with contextlib.suppress(Exception):
                    value = json.loads(r["value"])
                    # Older installs persisted every default. Leave custom lists intact.
                    if r["key"] == "study_app_keywords" and value == LEGACY_STUDY_APPS:
                        continue
                    cfg[r["key"]] = value
        return cfg

    @staticmethod
    def save_monitor_config(conn: sqlite3.Connection, updates: Dict[str, Any]) -> Dict[str, Any]:
        for k, v in updates.items():
            if k in DEFAULT_MONITOR_CONFIG and v is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO supervisor_config (key, value) VALUES (?, ?)",
                    (k, json.dumps(v)),
                )
        conn.commit()
        return Database.get_monitor_config(conn)


db = Database()
