from __future__ import annotations

import asyncio
import base64
import collections
import contextlib
import csv
import datetime
import io
import json
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple, TypeVar

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from bridge_client import BridgeClient
from miwear_v2 import MiBandV2Session, parse_rpk_metadata, wmo_to_xiaomi_condition

T = TypeVar("T")

DB_PATH = Path(os.environ.get("EVOKE_DB_PATH", "/app/data/evoke.db"))
STATIC_DIR = Path(__file__).resolve().parent / "static"
RPK_DEFAULT_PATH = DB_PATH.parent / "rpk" / "person-evoke-band.rpk"
RPK_APP_ID = "com.personevoke.band"

ble_lock = asyncio.Lock()
_rpk_sync_lock = asyncio.Lock()
_last_rule_alert_at: Dict[str, datetime.datetime] = {}
_last_poll_attempt_at: Optional[datetime.datetime] = None
_startup_dt: datetime.datetime = datetime.datetime.now()
_sse_clients: Set[asyncio.Queue[str]] = set()
_recent_band_events: collections.deque = collections.deque(maxlen=30)
_cached_sync_state: Optional[Dict[str, Any]] = None
_current_mac_app: Dict[str, Any] = {
    "app_name": "",
    "bundle_id": "",
    "tab_title": "",
    "tab_url": "",
    "category": "neutral",
    "status": "active",
    "idle_sec": 0.0,
    "screen_locked": False,
    "location_label": "",
    "updated_at": "",
}
_current_host_context: Dict[str, Any] = {
    "idle_sec": 0.0,
    "screen_locked": False,
    "power": {"power_source": "unknown", "battery_percent": None, "charging": None},
    "network": {"interface": "", "interface_type": "", "router_ip": "", "router_mac": ""},
    "hostname": "",
    "model": "",
    "updated_at": "",
}
_cached_apple_shared: Dict[str, Any] = {
    "ok": True,
    "fda_granted": False,
    "readable": {"knowledge_db": False, "dnd_db": False, "biome": False},
    "focus_mode": None,
    "screen_time_today": [],
}
_last_apple_shared_sync_at: Optional[datetime.datetime] = None
_distraction_streak_sec: int = 0
_last_hud_sync_at: Optional[datetime.datetime] = None
_cached_weather: Optional[Dict[str, Any]] = None
_last_weather_sync_at: Optional[datetime.datetime] = None


def _broadcast_event(event_type: str, data: Dict[str, Any]) -> None:
    if not _sse_clients:
        return
    msg = f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    for q in list(_sse_clients):
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            pass


class BandManager:
    """Keeps one persistent encrypted BLE session to the band with auto-reconnect."""

    def __init__(self) -> None:
        self._session: Optional[MiBandV2Session] = None
        self.connected: bool = False
        self.last_connected_at: str = ""
        self.last_error: Optional[str] = None
        self.companion_type: Optional[int] = None

    async def _open_fresh(self) -> MiBandV2Session:
        await self.close()
        uuid, key = _band_creds()
        sess = MiBandV2Session(uuid, key, event_callback=_on_band_event)
        try:
            await sess.open()
            self._session = sess
            self.connected = True
            self.companion_type = sess.companion_type
            self.last_connected_at = _now_str()
            self.last_error = None
            _broadcast_event(
                "band_connection",
                {"connected": True, "at": self.last_connected_at, "companion_type": self.companion_type},
            )
            return sess
        except Exception as exc:
            self.connected = False
            self.last_error = str(exc)
            _broadcast_event("band_connection", {"connected": False, "error": self.last_error})
            with contextlib.suppress(Exception):
                await sess.close()
            raise

    async def close(self) -> None:
        if self._session is not None:
            with contextlib.suppress(Exception):
                await self._session.close()
            self._session = None
        if self.connected:
            self.connected = False
            _broadcast_event("band_connection", {"connected": False})
        else:
            self.connected = False

    async def reconnect(self) -> Dict[str, Any]:
        async with ble_lock:
            await self._open_fresh()
            return {
                "ok": True,
                "connected": self.connected,
                "last_connected_at": self.last_connected_at,
            }

    async def disconnect(self) -> Dict[str, Any]:
        async with ble_lock:
            await self.close()
            return {"ok": True, "connected": False}

    async def run(self, fn: Callable[[MiBandV2Session], Awaitable[T]]) -> T:
        async with ble_lock:
            if self._session is None or not self._session.is_open:
                await self._open_fresh()
            assert self._session is not None
            try:
                return await fn(self._session)
            except HTTPException:
                raise
            except (ConnectionError, TimeoutError, RuntimeError, OSError) as first_exc:
                err_s = str(first_exc)
                still_alive = (
                    isinstance(first_exc, RuntimeError)
                    and "NACK" not in err_s
                    and "Bridge" not in err_s
                    and "disconnected" not in err_s.lower()
                    and "not_connected" not in err_s.lower()
                    and "not connected" not in err_s.lower()
                    and self._session is not None
                    and self._session.is_open
                )
                if still_alive:
                    raise
                await self.close()
                try:
                    await self._open_fresh()
                    assert self._session is not None
                    return await fn(self._session)
                except Exception as retry_exc:
                    self.connected = False
                    self.last_error = str(retry_exc)
                    await self.close()
                    raise retry_exc from first_exc


band_manager = BandManager()

MODE_ALIASES = {
    "once": "once",
    "单次": "once",
    "一次": "once",
    "仅一次": "once",
    "everyday": "everyday",
    "daily": "everyday",
    "每天": "everyday",
    "每日": "everyday",
    "workday": "workday",
    "工作日": "workday",
    "holiday": "holiday",
    "节假日": "holiday",
    "mon_to_fri": "mon_to_fri",
    "周一至周五": "mon_to_fri",
    "周一到周五": "mon_to_fri",
    "weekend": "weekend",
    "周末": "weekend",
    "weekly": "weekly",
    "每周": "weekly",
    "monthly": "monthly",
    "每月": "monthly",
    "yearly": "yearly",
    "每年": "yearly",
    "custom": "custom",
}

DEFAULT_MONITOR_CONFIG: Dict[str, Any] = {
    "monitor_enabled": True,
    "monitor_interval_min": 15,
    "battery_low_threshold": 20,
    "hr_high_threshold": 120,
    "hr_low_threshold": 45,
    "sedentary_alert_min": 60,
    "active_hours_start": "08:30",
    "active_hours_end": "22:30",
    "study_supervision_enabled": True,
    "alert_cooldown_min": 15,
    "mac_monitor_enabled": True,
    "mac_idle_threshold_sec": 180,
    "focus_whitelist": "Code,Cursor,Antigravity,Terminal,iTerm2,Obsidian,Notion,Preview,Xcode,PyCharm,Books",
    "distraction_blacklist": "Steam,WeChat,微信,Douyin,抖音,Bilibili,Weibo,Discord,QQ,Telegram",
    "focus_url_whitelist": "github.com,arxiv.org,stackoverflow.com,docs.,leetcode,notion.so,localhost,127.0.0.1,scholar.google",
    "distraction_url_blacklist": "bilibili.com,youtube.com,douyin.com,xiaohongshu.com,weibo.com,zhihu.com,reddit.com,twitch.tv,tiktok.com,x.com,twitter.com",
    "distraction_grace_sec": 30,
    "music_hud_enabled": True,
    "weather_city": "Beijing",
    "weather_lat": 39.9042,
    "weather_lon": 116.4074,
    "weather_auto_sync": True,
    "active_scene": "daily",
}


def _now_dt() -> datetime.datetime:
    return datetime.datetime.now()


def _now_str() -> str:
    return _now_dt().strftime("%Y-%m-%d %H:%M:%S")


def _db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = _db()
    try:
        conn.executescript(
            """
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
            """
        )
        for col_def in (
            "spo2_percent INTEGER",
            "stress_score INTEGER",
            "sleep_minutes INTEGER",
        ):
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute(f"ALTER TABLE health_snapshots ADD COLUMN {col_def}")
        for k, v in DEFAULT_MONITOR_CONFIG.items():
            conn.execute(
                "INSERT OR IGNORE INTO supervisor_config (key, value) VALUES (?, ?)",
                (k, json.dumps(v)),
            )
        conn.commit()
    finally:
        conn.close()


def log_action(source: str, action: str, status: str, detail: str) -> None:
    conn = _db()
    try:
        conn.execute(
            "INSERT INTO action_logs (created_at, source, action, status, detail) VALUES (?, ?, ?, ?, ?)",
            (_now_str(), source, action, status, detail[:500]),
        )
        conn.commit()
    finally:
        conn.close()


def _band_creds() -> tuple[str, str]:
    uuid = os.environ.get("BAND_UUID", "").strip()
    key = os.environ.get("BAND_AUTH_KEY", "").strip()
    if not uuid or not key:
        raise HTTPException(status_code=400, detail="BAND_UUID 或 BAND_AUTH_KEY 未配置")
    return uuid, key


def _parse_hhmm(val: str) -> tuple[int, int, str]:
    m = re.match(r"^\s*(\d{1,2})[:：](\d{1,2})\s*$", val)
    if not m:
        raise ValueError(f"无效时间格式: {val}（应为 HH:MM）")
    h, mn = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mn <= 59):
        raise ValueError(f"时间超出范围: {val}")
    return h, mn, f"{h:02d}:{mn:02d}"


def _parse_date_str(val: str) -> str:
    s = val.strip()
    dt = datetime.date.fromisoformat(s)
    return dt.isoformat()


def _parse_dt(val: str) -> datetime.datetime:
    s = val.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"无效日期时间格式: {val}（应为 YYYY-MM-DD HH:MM）")


def _normalize_dt_str(val: str, allow_empty: bool = False) -> str:
    if allow_empty and not val.strip():
        return ""
    return _parse_dt(val).strftime("%Y-%m-%d %H:%M")


def _normalize_mode(raw: Optional[str], default: str = "everyday") -> str:
    if not raw:
        return default
    cleaned = raw.strip().lower()
    return MODE_ALIASES.get(cleaned, MODE_ALIASES.get(raw.strip(), default))


def _get_monitor_config(conn: sqlite3.Connection) -> Dict[str, Any]:
    cfg = dict(DEFAULT_MONITOR_CONFIG)
    rows = conn.execute("SELECT key, value FROM supervisor_config").fetchall()
    for r in rows:
        if r["key"] in cfg:
            try:
                cfg[r["key"]] = json.loads(r["value"])
            except Exception:
                pass
    return cfg


def _save_monitor_config(conn: sqlite3.Connection, updates: Dict[str, Any]) -> Dict[str, Any]:
    for k, v in updates.items():
        if k in DEFAULT_MONITOR_CONFIG and v is not None:
            conn.execute(
                "INSERT OR REPLACE INTO supervisor_config (key, value) VALUES (?, ?)",
                (k, json.dumps(v)),
            )
    conn.commit()
    return _get_monitor_config(conn)


def _ts_to_str(ts: int) -> str:
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")


def _save_synced_health_data(conn: sqlite3.Connection, sync_res: Dict[str, Any]) -> Dict[str, Any]:
    MIN_VALID_TS = 1577836800  # 2020-01-01 00:00:00 UTC
    rows_to_upsert: List[tuple[int, str, str, float, str]] = []

    for s in sync_res.get("daily_samples") or []:
        ts = int(s["ts"])
        if ts < MIN_VALID_TS:
            continue
        rec_at = _ts_to_str(ts)
        if s.get("heart_rate") is not None:
            rows_to_upsert.append((ts, rec_at, "heart_rate", float(s["heart_rate"]), "daily"))
        if s.get("spo2") is not None:
            rows_to_upsert.append((ts, rec_at, "spo2", float(s["spo2"]), "daily"))
        if s.get("stress") is not None:
            rows_to_upsert.append((ts, rec_at, "stress", float(s["stress"]), "daily"))

    for s in sync_res.get("manual_samples") or []:
        ts = int(s["ts"])
        if ts < MIN_VALID_TS:
            continue
        rec_at = _ts_to_str(ts)
        metric = str(s.get("metric") or "")
        if metric in ("heart_rate", "spo2", "stress", "temperature"):
            rows_to_upsert.append((ts, rec_at, metric, float(s["value"]), "manual"))

    sleep_saved = 0
    now_s = _now_str()
    for sess in sync_res.get("sleep_sessions") or []:
        bed_ts = int(sess["bed_ts"])
        wakeup_ts = int(sess["wakeup_ts"])
        if bed_ts < MIN_VALID_TS or wakeup_ts < MIN_VALID_TS:
            continue
        for ts_i, v_i in sess.get("hr_samples") or []:
            if int(ts_i) >= MIN_VALID_TS:
                rows_to_upsert.append((int(ts_i), _ts_to_str(ts_i), "heart_rate", float(v_i), "sleep"))
        for ts_i, v_i in sess.get("spo2_samples") or []:
            if int(ts_i) >= MIN_VALID_TS:
                rows_to_upsert.append((int(ts_i), _ts_to_str(ts_i), "spo2", float(v_i), "sleep"))
        for ts_i, v_i in sess.get("respiratory_samples") or []:
            if int(ts_i) >= MIN_VALID_TS:
                rows_to_upsert.append((int(ts_i), _ts_to_str(ts_i), "respiratory_rate", float(v_i), "sleep"))

        existing = conn.execute("SELECT * FROM sleep_sessions WHERE bed_ts = ?", (bed_ts,)).fetchone()
        stages_list = sess.get("stages") or []
        if existing is not None:
            ex_wake = int(existing["wakeup_ts"] or 0)
            if ex_wake > wakeup_ts:
                continue
            stages_json = json.dumps(stages_list, ensure_ascii=False) if stages_list else str(existing["stages_json"] or "[]")
            total_m = int(sess.get("total_minutes") or existing["total_minutes"] or 0)
            deep_m = int(sess.get("deep_minutes") or existing["deep_minutes"] or 0)
            light_m = int(sess.get("light_minutes") or existing["light_minutes"] or 0)
            rem_m = int(sess.get("rem_minutes") or existing["rem_minutes"] or 0)
            awake_m = int(sess.get("awake_minutes") or existing["awake_minutes"] or 0)
            sq = sess.get("sleep_quality") if sess.get("sleep_quality") is not None else existing["sleep_quality"]
            ahr = sess.get("avg_hr") if sess.get("avg_hr") is not None else existing["avg_hr"]
            asp = sess.get("avg_spo2") if sess.get("avg_spo2") is not None else existing["avg_spo2"]
            msp = sess.get("min_spo2") if sess.get("min_spo2") is not None else existing["min_spo2"]
            arr = sess.get("avg_respiratory_rate") if sess.get("avg_respiratory_rate") is not None else existing["avg_respiratory_rate"]
        else:
            stages_json = json.dumps(stages_list, ensure_ascii=False)
            total_m = int(sess.get("total_minutes") or 0)
            deep_m = int(sess.get("deep_minutes") or 0)
            light_m = int(sess.get("light_minutes") or 0)
            rem_m = int(sess.get("rem_minutes") or 0)
            awake_m = int(sess.get("awake_minutes") or 0)
            sq = sess.get("sleep_quality")
            ahr = sess.get("avg_hr")
            asp = sess.get("avg_spo2")
            msp = sess.get("min_spo2")
            arr = sess.get("avg_respiratory_rate")

        conn.execute(
            """
            INSERT OR REPLACE INTO sleep_sessions (
                bed_ts, bed_at, wakeup_ts, wakeup_at, total_minutes,
                deep_minutes, light_minutes, rem_minutes, awake_minutes,
                sleep_quality, avg_hr, avg_spo2, min_spo2, avg_respiratory_rate,
                stages_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                bed_ts,
                _ts_to_str(bed_ts),
                wakeup_ts,
                _ts_to_str(wakeup_ts),
                total_m,
                deep_m,
                light_m,
                rem_m,
                awake_m,
                sq,
                ahr,
                asp,
                msp,
                arr,
                stages_json,
                now_s,
            ),
        )
        sleep_saved += 1

    if rows_to_upsert:
        conn.executemany(
            """
            INSERT OR REPLACE INTO health_metrics (ts, recorded_at, metric_type, value, source)
            VALUES (?, ?, ?, ?, ?)
            """,
            rows_to_upsert,
        )

    if rows_to_upsert or sleep_saved:
        lat = sync_res.get("latest") or {}
        parts = []
        if lat.get("heart_rate_bpm") is not None:
            parts.append(f"心率 {lat['heart_rate_bpm']}bpm")
        if lat.get("spo2_percent") is not None:
            parts.append(f"血氧 {lat['spo2_percent']}%")
        if lat.get("stress_score") is not None:
            parts.append(f"压力 {lat['stress_score']}")
        if lat.get("sleep_total_min") is not None:
            parts.append(f"睡眠 {lat['sleep_total_min']}m")
        if parts:
            conn.execute(
                """
                INSERT OR IGNORE INTO telemetry_events (
                    event_id, device_id, source, event_type, app_name, bundle_id,
                    detail, category, location_label, started_at, ended_at, duration_sec, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"band_hsync_{int(time.time())}",
                    "band-mi9pro",
                    "band_ble",
                    "health",
                    "手环体征文件同步",
                    "",
                    " · ".join(parts),
                    "health",
                    "",
                    now_s,
                    now_s,
                    0,
                    json.dumps({"metrics": len(rows_to_upsert), "sleep_sessions": sleep_saved, "latest": lat}, ensure_ascii=False),
                ),
            )
    conn.commit()
    return {"metrics_saved": len(rows_to_upsert), "sleep_sessions_saved": sleep_saved}


def _get_health_overview(conn: sqlite3.Connection, days: int = 7, limit: int = 200) -> Dict[str, Any]:
    cutoff_ts = int(time.time()) - max(1, int(days)) * 86400
    lim = max(10, min(int(limit), 500))

    def _latest_metric(mtype: str) -> Optional[Dict[str, Any]]:
        r = conn.execute(
            "SELECT ts, recorded_at, value, source FROM health_metrics WHERE metric_type = ? ORDER BY ts DESC LIMIT 1",
            (mtype,),
        ).fetchone()
        return dict(r) if r else None

    def _series(mtype: str) -> List[Dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT ts, recorded_at, value, source
            FROM health_metrics
            WHERE metric_type = ? AND ts >= ?
            ORDER BY ts DESC LIMIT ?
            """,
            (mtype, cutoff_ts, lim),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    latest_hr = _latest_metric("heart_rate")
    if latest_hr is None:
        snap_hr = conn.execute(
            "SELECT created_at, heart_rate_bpm FROM health_snapshots WHERE heart_rate_bpm IS NOT NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if snap_hr:
            dt_hr = datetime.datetime.strptime(snap_hr["created_at"], "%Y-%m-%d %H:%M:%S")
            latest_hr = {
                "ts": int(dt_hr.timestamp()),
                "recorded_at": snap_hr["created_at"],
                "value": int(snap_hr["heart_rate_bpm"]),
                "source": "realtime",
            }

    latest_spo2 = _latest_metric("spo2")
    latest_stress = _latest_metric("stress")
    latest_rr = _latest_metric("respiratory_rate")

    sleep_rows = conn.execute(
        "SELECT * FROM sleep_sessions ORDER BY wakeup_ts DESC LIMIT 7"
    ).fetchall()
    sleep_list: List[Dict[str, Any]] = []
    for r in sleep_rows:
        item = dict(r)
        try:
            item["stages"] = json.loads(item.pop("stages_json", "[]") or "[]")
        except Exception:
            item["stages"] = []
        sleep_list.append(item)

    latest_sleep = sleep_list[0] if sleep_list else None
    return {
        "latest": {
            "heart_rate_bpm": int(round(latest_hr["value"])) if latest_hr else None,
            "heart_rate_at": latest_hr["recorded_at"] if latest_hr else None,
            "spo2_percent": int(round(latest_spo2["value"])) if latest_spo2 else None,
            "spo2_at": latest_spo2["recorded_at"] if latest_spo2 else None,
            "stress_score": int(round(latest_stress["value"])) if latest_stress else None,
            "stress_at": latest_stress["recorded_at"] if latest_stress else None,
            "respiratory_rate_brpm": round(float(latest_rr["value"]), 1) if latest_rr else (latest_sleep.get("avg_respiratory_rate") if latest_sleep else None),
            "sleep_total_minutes": latest_sleep.get("total_minutes") if latest_sleep else None,
        },
        "hr_series": _series("heart_rate"),
        "spo2_series": _series("spo2"),
        "stress_series": _series("stress"),
        "latest_sleep": latest_sleep,
        "sleep_sessions": sleep_list,
    }


def _save_health_snapshot(
    conn: sqlite3.Connection,
    battery: Optional[Dict[str, Any]],
    stats: Optional[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    bat_pct = battery.get("level_percent") if battery else None
    charging = None
    if battery and battery.get("charging") is not None:
        charging = 1 if battery.get("charging") else 0
    steps = stats.get("steps") if stats and "steps" in stats else None
    calories = stats.get("calories") if stats and "calories" in stats else None
    hr = stats.get("heart_rate_bpm") if stats and "heart_rate_bpm" in stats else None
    standing = stats.get("standing_hours") if stats and "standing_hours" in stats else None
    if all(v is None for v in (bat_pct, steps, calories, hr, standing)):
        return None
    created_at = _now_str()
    now_ts = int(time.time())
    if hr is not None:
        conn.execute(
            "INSERT OR REPLACE INTO health_metrics (ts, recorded_at, metric_type, value, source) VALUES (?, ?, 'heart_rate', ?, 'realtime')",
            (now_ts, created_at, float(hr)),
        )
    spo2_row = conn.execute(
        "SELECT value FROM health_metrics WHERE metric_type = 'spo2' AND ts >= ? ORDER BY ts DESC LIMIT 1",
        (now_ts - 86400,),
    ).fetchone()
    stress_row = conn.execute(
        "SELECT value FROM health_metrics WHERE metric_type = 'stress' AND ts >= ? ORDER BY ts DESC LIMIT 1",
        (now_ts - 86400,),
    ).fetchone()
    sleep_row = conn.execute(
        "SELECT total_minutes FROM sleep_sessions WHERE wakeup_ts >= ? ORDER BY wakeup_ts DESC LIMIT 1",
        (now_ts - 36 * 3600,),
    ).fetchone()
    spo2_val = int(round(spo2_row["value"])) if spo2_row else None
    stress_val = int(round(stress_row["value"])) if stress_row else None
    sleep_val = int(sleep_row["total_minutes"]) if sleep_row else None

    cur = conn.execute(
        """
        INSERT INTO health_snapshots (
            created_at, battery_percent, charging, steps, calories, heart_rate_bpm, standing_hours,
            spo2_percent, stress_score, sleep_minutes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (created_at, bat_pct, charging, steps, calories, hr, standing, spo2_val, stress_val, sleep_val),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM health_snapshots WHERE id = ?", (cur.lastrowid,)).fetchone()
    if row:
        snap_dict = dict(row)
        try:
            _upsert_device(
                conn,
                device_id="band-mi9pro",
                name="小米手环 9 Pro",
                device_type="wearable",
                platform="xiaomi_band",
                status="online" if band_manager.connected else "offline",
                battery_percent=bat_pct,
                last_seen_at=created_at,
                meta={
                    "charging": bool(charging) if charging is not None else None,
                    "steps": steps,
                    "heart_rate_bpm": hr,
                    "spo2_percent": spo2_val,
                    "stress_score": stress_val,
                    "sleep_minutes": sleep_val,
                },
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO telemetry_events (
                    event_id, device_id, source, event_type, app_name, bundle_id,
                    detail, category, location_label, started_at, ended_at, duration_sec, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"band_snap_{snap_dict['id']}",
                    "band-mi9pro",
                    "band_ble",
                    "health",
                    "手环体征采集",
                    "",
                    f"步数 {steps if steps is not None else '--'} · 心率 {hr if hr is not None else '--'} bpm",
                    "health",
                    "",
                    created_at,
                    created_at,
                    0,
                    json.dumps(snap_dict, ensure_ascii=False),
                ),
            )
            conn.commit()
        except Exception:
            pass
        return snap_dict
    return None


def _can_fire_rule(rule_key: str, cooldown_min: int) -> bool:
    now = _now_dt()
    prev = _last_rule_alert_at.get(rule_key)
    if prev is not None and (now - prev).total_seconds() < max(1, cooldown_min) * 60:
        return False
    _last_rule_alert_at[rule_key] = now
    return True


def _in_active_hours(now: datetime.datetime, start_hhmm: str, end_hhmm: str) -> bool:
    try:
        sh, sm, _ = _parse_hhmm(start_hhmm)
        eh, em, _ = _parse_hhmm(end_hhmm)
    except ValueError:
        return True
    cur_m = now.hour * 60 + now.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m <= end_m:
        return start_m <= cur_m <= end_m
    return cur_m >= start_m or cur_m <= end_m


def _evaluate_snapshot_anomalies(
    conn: sqlite3.Connection, snap: Dict[str, Any], cfg: Dict[str, Any]
) -> List[Dict[str, str]]:
    alerts: List[Dict[str, str]] = []
    cooldown = int(cfg.get("alert_cooldown_min", 15))
    bat = snap.get("battery_percent")
    charging = bool(snap.get("charging"))
    if bat is not None and not charging and bat <= int(cfg.get("battery_low_threshold", 20)):
        if _can_fire_rule("battery_low", cooldown):
            alerts.append(
                {
                    "rule": "battery_low",
                    "level": "normal",
                    "title": "手环低电量提醒",
                    "message": f"手环当前电量仅剩 {bat}%，请及时充电以免错过监督提醒。",
                }
            )

    hr = snap.get("heart_rate_bpm")
    if hr is not None and hr > 0:
        if hr >= int(cfg.get("hr_high_threshold", 120)) and _can_fire_rule("hr_high", cooldown):
            alerts.append(
                {
                    "rule": "hr_high",
                    "level": "urgent",
                    "title": "心率偏高预警",
                    "message": f"监测到心率 {hr} bpm，高于阈值 {cfg['hr_high_threshold']}，请深呼吸休息。",
                }
            )
        elif hr <= int(cfg.get("hr_low_threshold", 45)) and _can_fire_rule("hr_low", cooldown):
            alerts.append(
                {
                    "rule": "hr_low",
                    "level": "urgent",
                    "title": "心率偏低预警",
                    "message": f"监测到心率 {hr} bpm，低于阈值 {cfg['hr_low_threshold']}，请留意身体状态。",
                }
            )

    now = _now_dt()
    sed_min = int(cfg.get("sedentary_alert_min", 60))
    if (
        sed_min > 0
        and snap.get("steps") is not None
        and _in_active_hours(now, str(cfg.get("active_hours_start", "08:30")), str(cfg.get("active_hours_end", "22:30")))
    ):
        cutoff = (now - datetime.timedelta(minutes=sed_min)).strftime("%Y-%m-%d %H:%M:%S")
        old_row = conn.execute(
            "SELECT steps, created_at FROM health_snapshots WHERE created_at <= ? AND steps IS NOT NULL ORDER BY id DESC LIMIT 1",
            (cutoff,),
        ).fetchone()
        if old_row is not None:
            delta = int(snap["steps"]) - int(old_row["steps"])
            if 0 <= delta < 15 and _can_fire_rule("sedentary_steps", cooldown):
                alerts.append(
                    {
                        "rule": "sedentary_steps",
                        "level": "normal",
                        "title": "久坐未活动提醒",
                        "message": f"过去 {sed_min} 分钟步数几乎无增长（+{delta} 步），起来走动喝口水吧！",
                    }
                )
    return alerts


async def _alert_band(
    title: str,
    message: str,
    level: str = "normal",
    source: str = "agent_supervisor",
    app_name: str = "Person Evoke",
) -> Dict[str, Any]:
    res = await band_manager.run(
        lambda band: band.send_alert(title=title, message=message, level=level, app_name=app_name)
    )
    log_action(source, f"alert:{level}", "ok", f"{title}: {message}")
    return res


def _format_focus_session(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    d = dict(row)
    now = _now_dt()
    try:
        ends_dt = datetime.datetime.strptime(d["ends_at"], "%Y-%m-%d %H:%M:%S")
        d["remaining_seconds"] = max(0, int((ends_dt - now).total_seconds()))
    except Exception:
        d["remaining_seconds"] = 0
    try:
        started_dt = datetime.datetime.strptime(d["started_at"], "%Y-%m-%d %H:%M:%S")
        d["elapsed_seconds"] = max(0, int((now - started_dt).total_seconds()))
    except Exception:
        d["elapsed_seconds"] = 0
    d["checkin_pending"] = bool(d.get("checkin_pending_since"))
    if d.get("next_checkin_at"):
        try:
            nxt_dt = datetime.datetime.strptime(d["next_checkin_at"], "%Y-%m-%d %H:%M:%S")
            d["next_checkin_in_seconds"] = max(0, int((nxt_dt - now).total_seconds()))
        except Exception:
            d["next_checkin_in_seconds"] = None
    else:
        d["next_checkin_in_seconds"] = None
    return d


def parse_batch_text(raw_text: str) -> List[Dict[str, Any]]:
    text = raw_text.strip()
    if not text:
        return []

    if text.startswith("["):
        arr = json.loads(text)
        if not isinstance(arr, list):
            raise ValueError("JSON 批量内容必须是数组")
        items: List[Dict[str, Any]] = []
        for idx, obj in enumerate(arr):
            if not isinstance(obj, dict):
                raise ValueError(f"JSON 第 {idx + 1} 项不是对象")
            h, m, hhmm = _parse_hhmm(str(obj.get("time", "")))
            label = str(obj.get("label") or obj.get("title") or "提醒").strip()
            message = str(obj.get("message") or label).strip()
            mode = _normalize_mode(str(obj.get("mode", "everyday")))
            enabled = bool(obj.get("enabled", True))
            vibrate = bool(obj.get("vibrate", False))
            items.append(
                {
                    "hour": h,
                    "minute": m,
                    "time": hhmm,
                    "label": label,
                    "message": message,
                    "mode": mode,
                    "enabled": enabled,
                    "vibrate": vibrate,
                }
            )
        return items

    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return []

    if lines[0].lower().startswith("time,"):
        items = []
        reader = csv.DictReader(io.StringIO("\n".join(lines)))
        for row in reader:
            h, m, hhmm = _parse_hhmm(row.get("time", ""))
            label = (row.get("label") or row.get("title") or "提醒").strip()
            message = (row.get("message") or label).strip()
            mode = _normalize_mode(row.get("mode"))
            enabled_raw = str(row.get("enabled", "true")).strip().lower()
            enabled = enabled_raw not in ("0", "false", "no", "off", "禁用")
            items.append(
                {
                    "hour": h,
                    "minute": m,
                    "time": hhmm,
                    "label": label,
                    "message": message,
                    "mode": mode,
                    "enabled": enabled,
                    "vibrate": False,
                }
            )
        return items

    items = []
    for ln in lines:
        if "," in ln and "|" not in ln:
            parts = [p.strip() for p in ln.split(",")]
            h, m, hhmm = _parse_hhmm(parts[0])
            label = parts[1] if len(parts) > 1 and parts[1] else "提醒"
            mode = _normalize_mode(parts[2] if len(parts) > 2 else None)
            enabled = True
            if len(parts) > 3:
                enabled = parts[3].lower() not in ("0", "false", "no", "off", "禁用")
            items.append(
                {
                    "hour": h,
                    "minute": m,
                    "time": hhmm,
                    "label": label,
                    "message": label,
                    "mode": mode,
                    "enabled": enabled,
                    "vibrate": False,
                }
            )
            continue

        left, right = (ln.split("|", 1) + [""])[:2]
        m = re.match(r"^\s*(\d{1,2}[:：]\d{1,2})\s*(.*)$", left.strip())
        if not m:
            raise ValueError(f"无法解析行: {ln}")
        h, mn, hhmm = _parse_hhmm(m.group(1))
        label = m.group(2).strip() or "提醒"
        mode = _normalize_mode(right.strip() if right else None)
        items.append(
            {
                "hour": h,
                "minute": mn,
                "time": hhmm,
                "label": label,
                "message": label,
                "mode": mode,
                "enabled": True,
                "vibrate": False,
            }
        )
    return items


def _routine_matches_day(mode: str, dt: datetime.datetime) -> bool:
    wd = dt.weekday()
    if mode in ("everyday", "once"):
        return True
    if mode in ("workday", "mon_to_fri"):
        return wd < 5
    if mode == "weekend":
        return wd >= 5
    return True


async def _fire_routine(row: sqlite3.Row, source: str = "scheduler") -> Dict[str, Any]:
    async def _do(band: MiBandV2Session) -> Dict[str, Any]:
        res = await band.send_notification(title=row["title"], message=row["message"], app_name="Person Evoke")
        if row["vibrate"]:
            await band.vibrate_motor(duration_ms=350, repeats=2, strength=100)
        return res

    res = await band_manager.run(_do)
    log_action(source, f"routine:{row['time']} {row['title']}", "ok", json.dumps(res, ensure_ascii=False))
    return res


def _classify_mac_app(
    app_name: str,
    bundle_id: str,
    cfg: Dict[str, Any],
    tab_title: str = "",
    tab_url: str = "",
) -> Tuple[str, str]:
    host = ""
    if tab_url:
        try:
            host = (urllib.parse.urlparse(tab_url).hostname or "").lower().removeprefix("www.")
        except Exception:
            host = ""
    label = f"{app_name} · {host}" if (app_name and host) else (app_name or host)

    tab_hay = f"{tab_url} {tab_title}".lower().strip()
    if tab_hay:
        url_bl = [x.strip().lower() for x in str(cfg.get("distraction_url_blacklist", "")).split(",") if x.strip()]
        if any(kw in tab_hay for kw in url_bl):
            return "distraction", label
        url_wl = [x.strip().lower() for x in str(cfg.get("focus_url_whitelist", "")).split(",") if x.strip()]
        if any(kw in tab_hay for kw in url_wl):
            return "focus", label

    hay = f"{app_name} {bundle_id}".lower()
    if not hay.strip():
        return "neutral", label
    bl = [x.strip().lower() for x in str(cfg.get("distraction_blacklist", "")).split(",") if x.strip()]
    for kw in bl:
        if kw in hay:
            return "distraction", label
    wl = [x.strip().lower() for x in str(cfg.get("focus_whitelist", "")).split(",") if x.strip()]
    for kw in wl:
        if kw in hay:
            return "focus", label
    return "neutral", label


_CITY_COORDS_FALLBACK: Dict[str, Tuple[str, float, float]] = {
    "beijing": ("Beijing", 39.9042, 116.4074),
    "北京": ("北京", 39.9042, 116.4074),
    "shanghai": ("Shanghai", 31.2304, 121.4737),
    "上海": ("上海", 31.2304, 121.4737),
    "guangzhou": ("Guangzhou", 23.1291, 113.2644),
    "广州": ("广州", 23.1291, 113.2644),
    "shenzhen": ("Shenzhen", 22.5431, 114.0579),
    "深圳": ("深圳", 22.5431, 114.0579),
    "hangzhou": ("Hangzhou", 30.2741, 120.1551),
    "杭州": ("杭州", 30.2741, 120.1551),
    "nanjing": ("Nanjing", 32.0603, 118.7969),
    "南京": ("南京", 32.0603, 118.7969),
    "chengdu": ("Chengdu", 30.5728, 104.0668),
    "成都": ("成都", 30.5728, 104.0668),
    "wuhan": ("Wuhan", 30.5928, 114.3055),
    "武汉": ("武汉", 30.5928, 114.3055),
    "xian": ("Xi'an", 34.3416, 108.9398),
    "西安": ("西安", 34.3416, 108.9398),
    "chongqing": ("Chongqing", 29.4316, 106.9123),
    "重庆": ("重庆", 29.4316, 106.9123),
    "tianjin": ("Tianjin", 39.3434, 117.3616),
    "天津": ("天津", 39.3434, 117.3616),
    "suzhou": ("Suzhou", 31.2989, 120.5853),
    "苏州": ("苏州", 31.2989, 120.5853),
}

_XIAOMI_WEATHER_LABELS: Dict[int, str] = {
    0: "晴", 1: "多云", 2: "阴", 4: "雷阵雨", 7: "小雨", 8: "中雨", 9: "大雨",
    14: "小雪", 15: "中雪", 16: "大雪", 18: "雾", 19: "冻雨",
}


def _wind_kmh_to_beaufort(kmh: float) -> int:
    thresholds = (1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118)
    for idx, t in enumerate(thresholds):
        if kmh < t:
            return idx
    return 12


def _http_get_json(url: str, timeout: float = 6.0, retries: int = 2) -> Dict[str, Any]:
    last_exc: Optional[Exception] = None
    for idx in range(max(1, retries)):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "PersonEvoke/1.0", "Connection": "close"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_exc = exc
            if idx + 1 < retries:
                import time as _t
                _t.sleep(0.25)
    assert last_exc is not None
    raise last_exc


async def _geocode_city(city: str) -> Tuple[str, float, float]:
    c = (city or "Beijing").strip()
    key = c.lower()
    if key in _CITY_COORDS_FALLBACK:
        return _CITY_COORDS_FALLBACK[key]
    url = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(c)}&count=1&language=zh&format=json"
    try:
        data = await asyncio.to_thread(_http_get_json, url, 5.0)
        res = (data.get("results") or [])
        if res:
            top = res[0]
            return str(top.get("name") or c), float(top["latitude"]), float(top["longitude"])
    except Exception:
        pass
    return c, 39.9042, 116.4074


async def _fetch_open_meteo(city: str, lat: float, lon: float) -> Dict[str, Any]:
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat:.4f}&longitude={lon:.4f}"
        "&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m,wind_direction_10m,surface_pressure"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset"
        "&timezone=auto&forecast_days=5"
    )
    data = await asyncio.to_thread(_http_get_json, url, 6.0)
    cur = data.get("current") or {}
    cond_code = wmo_to_xiaomi_condition(cur.get("weather_code"))
    temp_c = int(round(float(cur.get("temperature_2m", 20.0))))
    tz_off = "+08:00"
    daily_raw = data.get("daily") or {}
    times = daily_raw.get("time") or []
    wcodes = daily_raw.get("weather_code") or []
    tmaxs = daily_raw.get("temperature_2m_max") or []
    tmins = daily_raw.get("temperature_2m_min") or []
    sunrises = daily_raw.get("sunrise") or []
    sunsets = daily_raw.get("sunset") or []

    def _fmt_sun(v: str) -> str:
        if not v:
            return ""
        return f"{v}:00{tz_off}" if len(v) == 16 else v

    daily_list: List[Dict[str, Any]] = []
    for i in range(len(times)):
        daily_list.append(
            {
                "date": times[i],
                "condition_code": wmo_to_xiaomi_condition(wcodes[i] if i < len(wcodes) else 1),
                "max_temp": int(round(float(tmaxs[i] if i < len(tmaxs) else temp_c + 3))),
                "min_temp": int(round(float(tmins[i] if i < len(tmins) else temp_c - 3))),
                "sunrise": _fmt_sun(str(sunrises[i])) if i < len(sunrises) else "",
                "sunset": _fmt_sun(str(sunsets[i])) if i < len(sunsets) else "",
            }
        )
    return {
        "city": city,
        "lat": lat,
        "lon": lon,
        "current": {
            "temp_c": temp_c,
            "condition_code": cond_code,
            "condition_text": _XIAOMI_WEATHER_LABELS.get(cond_code, "多云"),
            "humidity": int(round(float(cur.get("relative_humidity_2m", 50)))),
            "wind_level": _wind_kmh_to_beaufort(float(cur.get("wind_speed_10m", 8.0))),
            "wind_dir": str(int(round(float(cur.get("wind_direction_10m", 0))))),
            "pressure_hpa": float(cur.get("surface_pressure", 1013.0)),
        },
        "daily": daily_list,
        "fetched_at": _now_str(),
    }


async def _sync_weather_to_band(
    city: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    source: str = "web",
) -> Dict[str, Any]:
    global _cached_weather, _last_weather_sync_at
    conn = _db()
    try:
        cfg = _get_monitor_config(conn)
        target_city = (city or str(cfg.get("weather_city") or "Beijing")).strip()
        if city and (lat is None or lon is None):
            resolved_city, resolved_lat, resolved_lon = await _geocode_city(target_city)
            _save_monitor_config(conn, {"weather_city": resolved_city, "weather_lat": resolved_lat, "weather_lon": resolved_lon})
        else:
            resolved_city = target_city
            resolved_lat = float(lat if lat is not None else cfg.get("weather_lat", 39.9042))
            resolved_lon = float(lon if lon is not None else cfg.get("weather_lon", 116.4074))
    finally:
        conn.close()

    weather_data = await _fetch_open_meteo(resolved_city, resolved_lat, resolved_lon)
    sync_res = await band_manager.run(
        lambda band: band.sync_weather(resolved_city, weather_data["current"], weather_data["daily"])
    )
    _cached_weather = {**weather_data, "band_sync": sync_res}
    _last_weather_sync_at = _now_dt()
    log_action(
        source,
        "sync_weather",
        "ok",
        f"{resolved_city} {weather_data['current']['temp_c']}°C {weather_data['current']['condition_text']}",
    )
    _broadcast_event("weather_update", _cached_weather)
    return {"ok": True, "weather": _cached_weather}


async def _trigger_mac_find_phone() -> None:
    try:
        async with BridgeClient() as client:
            res = await client.notify_mac(
                "手环正在找你的 Mac！",
                "小米手环 9 Pro 触发了「找手机」响铃提醒",
                "Glass",
            )
        log_action("band_button", "mac_find_alert", "ok" if res.get("ok") else "error", json.dumps(res, ensure_ascii=False))
    except Exception as exc:
        log_action("band_button", "mac_find_alert", "error", str(exc))


def _compute_focus_hud_text(conn: sqlite3.Connection) -> tuple[int, str, str]:
    row = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        cnt = conn.execute(
            "SELECT COUNT(*) FROM study_tasks WHERE status IN ('pending', 'active', 'overdue')"
        ).fetchone()[0]
        return 0, "待机 · 下曲冲刺 · 播刷新", f"待办 {cnt} 项 · 音量+/-切模式"
    fmt = _format_focus_session(row)
    assert fmt is not None
    rem_min = max(0, (fmt["remaining_seconds"] + 59) // 60)
    if fmt["checkin_pending"]:
        return 1, f"⏰ 请打卡: {row['title']}", f"剩 {rem_min}m · 点播放确认"
    return 1, f"专注: {row['title']}", f"剩 {rem_min}m · 上曲结束/下曲+5m"


async def _push_focus_music_hud(
    state_override: Optional[int] = None,
    track_override: Optional[str] = None,
    artist_override: Optional[str] = None,
    volume_override: int = 50,
) -> None:
    if not band_manager.connected:
        return
    conn = _db()
    try:
        cfg = _get_monitor_config(conn)
        if not cfg.get("music_hud_enabled", True) and track_override is None:
            return
        st, tr, ar = _compute_focus_hud_text(conn)
    finally:
        conn.close()
    if state_override is not None:
        st = state_override
    if track_override is not None:
        tr = track_override
    if artist_override is not None:
        ar = artist_override
    with contextlib.suppress(Exception):
        await band_manager.run(lambda band: band.set_music_info(state=st, track=tr, artist=ar, volume=volume_override))


async def _complete_active_checkin(source: str = "band_button") -> Optional[Dict[str, Any]]:
    now = _now_dt()
    now_s = now.strftime("%Y-%m-%d %H:%M:%S")
    conn = _db()
    try:
        row = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        interval = int(row["checkin_interval_min"])
        next_s = (now + datetime.timedelta(minutes=interval)).strftime("%Y-%m-%d %H:%M:%S") if interval > 0 else ""
        conn.execute(
            "UPDATE focus_sessions SET last_checkin_at = ?, checkin_pending_since = '', next_checkin_at = ? WHERE id = ?",
            (now_s, next_s, row["id"]),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (row["id"],)).fetchone()
    finally:
        conn.close()
    log_action(source, "focus_checkin", "ok", f"session={row['id']} title={row['title']}")
    fmt = _format_focus_session(updated)
    _broadcast_event("focus_update", {"session": fmt, "source": source})
    if source != "band_rpk":
        asyncio.create_task(_sync_rpk_state_bg(alert_text=f"已打卡 ✓ {fmt['title']}"))
    return fmt


async def _extend_active_focus(minutes: int = 5, source: str = "band_button") -> Optional[Dict[str, Any]]:
    conn = _db()
    try:
        row = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
        if row is None:
            return None
        ends_dt = datetime.datetime.strptime(row["ends_at"], "%Y-%m-%d %H:%M:%S") + datetime.timedelta(minutes=minutes)
        new_ends = ends_dt.strftime("%Y-%m-%d %H:%M:%S")
        new_planned = int(row["planned_minutes"]) + minutes
        conn.execute(
            "UPDATE focus_sessions SET ends_at = ?, planned_minutes = ? WHERE id = ?",
            (new_ends, new_planned, row["id"]),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (row["id"],)).fetchone()
    finally:
        conn.close()
    log_action(source, "focus_extend", "ok", f"+{minutes}m session={row['id']}")
    fmt = _format_focus_session(updated)
    _broadcast_event("focus_update", {"session": fmt, "source": source})
    if source != "band_rpk":
        asyncio.create_task(_sync_rpk_state_bg(alert_text=f"已延长 +{minutes}m"))
    return fmt


async def _sync_rpk_state_bg(
    alert_text: str = "",
    app_id: str = RPK_APP_ID,
    launch: bool = True,
    sync_connected: Optional[bool] = None,
) -> None:
    if not band_manager.connected:
        return
    if sync_connected is None:
        sync_connected = bool(launch)
    async with _rpk_sync_lock:
        if not band_manager.connected:
            return
        conn = _db()
        try:
            payload = _build_rpk_state_payload(conn, alert_text=alert_text)
        finally:
            conn.close()
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        try:
            await band_manager.run(
                lambda band: band.send_rpk_message(
                    app_id, raw, launch=launch, sync_connected=bool(sync_connected)
                )
            )
            log_action(
                "agent_rpk",
                "rpk_sync",
                "ok",
                f"{app_id} {len(raw)}B scene={payload.get('s')} active={payload.get('a')}",
            )
        except Exception as exc:
            if "not installed" not in str(exc).lower():
                log_action("agent_rpk", "rpk_sync", "error", str(exc))


def _build_rpk_state_payload(conn: sqlite3.Connection, alert_text: str = "") -> Dict[str, Any]:
    b = _build_briefing_data(conn)
    af = b.get("active_focus")
    mac = b.get("current_mac_app") or {}
    w = b.get("weather") or {}
    w_cur = w.get("current") or {}
    w_str = f"{w_cur.get('temp_c')}°C {w_cur.get('condition_text', '')}".strip() if w_cur else ""
    title = (af.get("title") if af else "待机中") or "待机中"
    mac_label = str(mac.get("display_label") or mac.get("app_name") or "--")
    out: Dict[str, Any] = {
        "t": title[:16],
        "s": b.get("active_scene", "daily"),
        "a": af is not None,
        "r": int(af.get("remaining_seconds", 0)) if af else 0,
        "c": bool(af.get("checkin_pending")) if af else False,
        "m": mac_label[:14],
        "mc": str(mac.get("category") or "neutral"),
        "rt": int(b.get("focus_ratio_percent", 100)),
        "b": b.get("battery_percent") if b.get("battery_percent") is not None else "--",
        "w": w_str[:12],
    }
    if alert_text:
        out["msg"] = alert_text[:20]
    return out


async def _on_band_event(evt: Dict[str, Any]) -> None:
    record = {"at": _now_str(), **evt}
    _recent_band_events.appendleft(record)
    _broadcast_event("band_event", record)
    etype = evt.get("type")

    if etype == "media_key":
        key = evt.get("key")
        if key in ("play", "pause"):
            res = await _complete_active_checkin(source="band_button")
            if res is not None:
                asyncio.create_task(_push_focus_music_hud(1, f"已打卡 ✓ {res['title']}", f"剩 {max(0, (res['remaining_seconds']+59)//60)}m"))
            else:
                log_action("band_button", "media_sync", "ok", "play/pause -> sync hud & rpk")
                asyncio.create_task(_push_focus_music_hud())
                asyncio.create_task(_sync_rpk_state_bg(alert_text="已刷新同步", launch=False))
        elif key == "next":
            res = await _extend_active_focus(5, source="band_button")
            if res is not None:
                asyncio.create_task(_push_focus_music_hud(1, f"已延长 +5m · {res['title']}", f"共 {res['planned_minutes']}m"))
            else:
                with contextlib.suppress(Exception):
                    await _apply_scene_impl(SceneApplyReq(scene="deep_focus"), push_rpk=True)
                log_action("band_button", "scene:deep_focus", "ok", "next key -> start deep_focus")
                asyncio.create_task(_push_focus_music_hud())
        elif key == "prev":
            conn = _db()
            try:
                has_active = conn.execute("SELECT id FROM focus_sessions WHERE status = 'active' LIMIT 1").fetchone() is not None
            finally:
                conn.close()
            if has_active:
                with contextlib.suppress(Exception):
                    await _stop_study_focus_impl(FocusStopReq(status="aborted", mark_task_completed=False), push_rpk=True)
                log_action("band_button", "focus_stop", "ok", "prev key -> stop focus")
                asyncio.create_task(_push_focus_music_hud())
            else:
                snap = (_cached_sync_state or {}).get("battery") or {}
                stats = (_cached_sync_state or {}).get("stats") or {}
                bat = snap.get("level_percent", "--")
                steps = stats.get("steps", "--")
                asyncio.create_task(
                    _alert_band("手环状态速览", f"电量 {bat}% · 今日步数 {steps}", level="gentle", source="band_button")
                )
                asyncio.create_task(_sync_rpk_state_bg(alert_text="已同步最新状态", launch=False))
        elif key == "volume":
            vol = evt.get("volume")
            if isinstance(vol, int) and vol > 50:
                with contextlib.suppress(Exception):
                    await _apply_scene_impl(SceneApplyReq(scene="deep_focus"), push_rpk=True)
                log_action("band_button", "vol_up", "ok", f"vol={vol} -> deep_focus")
                asyncio.create_task(_push_focus_music_hud())
            elif isinstance(vol, int) and vol < 50:
                with contextlib.suppress(Exception):
                    await _apply_scene_impl(SceneApplyReq(scene="daily"), push_rpk=True)
                log_action("band_button", "vol_down", "ok", f"vol={vol} -> daily")
                asyncio.create_task(_push_focus_music_hud())
    elif etype == "camera_shutter":
        log_action("band_button", "camera_shutter", "ok", "sync rpk + push briefing")
        conn = _db()
        try:
            b = _build_briefing_data(conn)
        finally:
            conn.close()
        asyncio.create_task(_push_focus_music_hud())
        asyncio.create_task(_sync_rpk_state_bg(alert_text="快门触发：已刷新同步", launch=True))
        asyncio.create_task(_alert_band("状态已同步", b["summary_line"], level="gentle", source="band_button"))
    elif etype == "music_get":
        asyncio.create_task(_push_focus_music_hud())
    elif etype in ("notif_open_on_phone", "notif_dismiss"):
        conn = _db()
        try:
            row = conn.execute(
                "SELECT id FROM focus_sessions WHERE status = 'active' AND checkin_pending_since != '' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
        if row is not None:
            res = await _complete_active_checkin(source="band_notif")
            if res is not None:
                asyncio.create_task(_push_focus_music_hud(1, f"通知打卡 ✓ {res['title']}", "继续专注"))
    elif etype == "find_phone" and evt.get("active"):
        log_action("band_button", "find_phone", "ok", "triggered from band -> mac alert")
        _broadcast_event("band_find_phone", {"at": _now_str()})
        asyncio.create_task(_trigger_mac_find_phone())
    elif etype == "weather_request":
        conn = _db()
        try:
            auto = bool(_get_monitor_config(conn).get("weather_auto_sync", True))
        finally:
            conn.close()
        now = _now_dt()
        if auto and (_last_weather_sync_at is None or (now - _last_weather_sync_at).total_seconds() >= 900):
            asyncio.create_task(_sync_weather_to_band(source="band_weather_req"))
    elif etype == "rpk_installed":
        log_action("band_rpk", "installed", "ok", "band reported rpk install finished")
        _broadcast_event("rpk_installed", {"at": _now_str()})
    elif etype == "rpk_status_request":
        hs_app = str(evt.get("app_id") or RPK_APP_ID)
        log_action("band_rpk", "status_req", "ok", hs_app)
        asyncio.create_task(_sync_rpk_state_bg(app_id=hs_app, launch=False))
    elif etype == "rpk_status_report":
        log_action("band_rpk", f"status_report:{evt.get('status')}", "ok", str(evt.get("app_id") or ""))
    elif etype == "rpk_handshake":
        pid = evt.get("pid")
        hs_app = str(evt.get("app_id") or RPK_APP_ID)
        log_action("band_rpk", f"handshake:{pid}", "ok", hs_app)
        if pid in (4, 5, 6):
            asyncio.create_task(_sync_rpk_state_bg(app_id=hs_app, launch=False))
    elif etype == "rpk_message":
        app_id = str(evt.get("app_id") or RPK_APP_ID)
        data = evt.get("data")
        if isinstance(data, str) and data.lstrip().startswith(("{", "[")):
            with contextlib.suppress(Exception):
                data = json.loads(data)
        if data is None and isinstance(evt.get("text"), str):
            with contextlib.suppress(Exception):
                data = json.loads(evt["text"])
        if isinstance(data, dict):
            act = str(data.get("action") or "").lower()
            log_action("band_rpk", f"msg:{act or 'raw'}", "ok", str(evt.get("text") or "")[:120])
            if act == "checkin":
                res = await _complete_active_checkin(source="band_rpk")
                msg = f"打卡成功 ✓ {res['title']}" if res else "暂无专注中任务"
                asyncio.create_task(_sync_rpk_state_bg(alert_text=msg, app_id=app_id, launch=False))
            elif act == "extend":
                mins = max(1, min(60, int(data.get("minutes", 5))))
                res = await _extend_active_focus(mins, source="band_rpk")
                msg = f"已延长 +{mins}m" if res else "暂无专注中任务"
                asyncio.create_task(_sync_rpk_state_bg(alert_text=msg, app_id=app_id, launch=False))
            elif act == "scene":
                sc = str(data.get("scene") or "daily")
                with contextlib.suppress(Exception):
                    await _apply_scene_impl(SceneApplyReq(scene=sc), push_rpk=False)
                sc_name = {"deep_focus": "深度冲刺", "daily": "日常办公", "rest": "午休勿扰"}.get(sc, sc)
                asyncio.create_task(_sync_rpk_state_bg(alert_text=f"已切至 {sc_name}", app_id=app_id, launch=False))
            elif act == "stop":
                with contextlib.suppress(Exception):
                    await _stop_study_focus_impl(FocusStopReq(status="aborted", mark_task_completed=False), push_rpk=False)
                asyncio.create_task(_sync_rpk_state_bg(alert_text="专注已结束", app_id=app_id, launch=False))
            elif act == "sync":
                asyncio.create_task(_sync_rpk_state_bg(alert_text="已刷新 ✓", app_id=app_id, launch=False))
        else:
            log_action("band_rpk", "msg:raw", "ok", str(evt.get("text") or "")[:120])


def _build_briefing_data(conn: sqlite3.Connection) -> Dict[str, Any]:
    now = _now_dt()
    today_prefix = now.strftime("%Y-%m-%d")
    cfg = _get_monitor_config(conn)
    snap = conn.execute("SELECT * FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    active_focus = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
    pending_tasks = conn.execute(
        "SELECT * FROM study_tasks WHERE status IN ('pending', 'active', 'overdue') ORDER BY id DESC"
    ).fetchall()
    overdue_count = sum(1 for t in pending_tasks if t["status"] == "overdue")
    events = conn.execute(
        "SELECT * FROM calendar_events WHERE enabled = 1 AND end_time >= ? ORDER BY start_time ASC LIMIT 5",
        (now.strftime("%Y-%m-%d %H:%M"),),
    ).fetchall()
    act_rows = conn.execute(
        "SELECT category, SUM(duration_sec) AS secs FROM app_activity WHERE created_at LIKE ? GROUP BY category",
        (f"{today_prefix}%",),
    ).fetchall()
    cat_sec = {r["category"]: int(r["secs"] or 0) for r in act_rows}
    focus_min = round(cat_sec.get("focus", 0) / 60, 1)
    distract_min = round(cat_sec.get("distraction", 0) / 60, 1)
    neutral_min = round(cat_sec.get("neutral", 0) / 60, 1)
    tracked_min = focus_min + distract_min
    focus_ratio = round((focus_min / tracked_min) * 100) if tracked_min > 0 else 100

    snap_d = dict(snap) if snap else {}
    health_ov = _get_health_overview(conn, days=7, limit=40)
    h_latest = health_ov.get("latest") or {}
    cached_stats = (_cached_sync_state or {}).get("stats") or {}
    cached_bat = (_cached_sync_state or {}).get("battery") or {}
    bat = snap_d.get("battery_percent") if snap_d.get("battery_percent") is not None else cached_bat.get("level_percent")
    steps = snap_d.get("steps") if snap_d.get("steps") is not None else cached_stats.get("steps")
    hr = snap_d.get("heart_rate_bpm") if snap_d.get("heart_rate_bpm") is not None else (cached_stats.get("heart_rate_bpm") or h_latest.get("heart_rate_bpm"))
    spo2_val = snap_d.get("spo2_percent") if snap_d.get("spo2_percent") is not None else h_latest.get("spo2_percent")
    stress_val = snap_d.get("stress_score") if snap_d.get("stress_score") is not None else h_latest.get("stress_score")
    latest_sleep = health_ov.get("latest_sleep")
    next_ev = dict(events[0]) if events else None

    tips: List[str] = []
    if overdue_count > 0:
        tips.append(f"有 {overdue_count} 项学习任务已逾期，建议优先开启 25 分钟番茄清理。")
    if active_focus is None and pending_tasks:
        tips.append(f"当前待办 {len(pending_tasks)} 项，推荐开启专注监督防走神。")
    if bat is not None and not snap_d.get("charging") and bat <= int(cfg.get("battery_low_threshold", 20)):
        tips.append(f"手环电量仅剩 {bat}%，请尽快充电。")
    if tracked_min >= 10 and focus_ratio < 70:
        tips.append(f"今日电脑专注率 {focus_ratio}%（摸鱼 {distract_min} 分钟），注意减少干扰应用。")
    if next_ev:
        tips.append(f"下一日程：{next_ev['start_time'][11:16]} {next_ev['title']}")
    if not tips:
        tips.append("当前节奏良好，保持专注与规律喝水！")

    summary_line = (
        f"电量 {bat if bat is not None else '--'}% · 步数 {steps if steps is not None else '--'} · "
        f"专注率 {focus_ratio}% · 待办 {len(pending_tasks)} 项"
    )
    return {
        "generated_at": _now_str(),
        "battery_percent": bat,
        "charging": bool(snap_d.get("charging") if snap_d else cached_bat.get("charging")),
        "steps": steps,
        "heart_rate_bpm": hr,
        "spo2_percent": spo2_val,
        "stress_score": stress_val,
        "latest_sleep": latest_sleep,
        "focus_minutes": focus_min,
        "distraction_minutes": distract_min,
        "neutral_minutes": neutral_min,
        "focus_ratio_percent": focus_ratio,
        "active_focus": _format_focus_session(active_focus),
        "pending_tasks_count": len(pending_tasks),
        "overdue_tasks_count": overdue_count,
        "next_event": next_ev,
        "current_mac_app": _current_mac_app,
        "weather": _cached_weather,
        "active_scene": cfg.get("active_scene", "daily"),
        "summary_line": summary_line,
        "recommendation": " ".join(tips),
    }


def _normalize_mac(mac: str) -> str:
    parts = [p.strip().lower() for p in (mac or "").split(":")]
    if len(parts) == 6 and all(re.fullmatch(r"[0-9a-f]{1,2}", p) for p in parts):
        return ":".join(p.zfill(2) for p in parts)
    return (mac or "").strip().lower()


def _resolve_place_label(conn: sqlite3.Connection, router_mac: str) -> str:
    norm = _normalize_mac(router_mac)
    if not norm:
        return ""
    row = conn.execute("SELECT label FROM place_rules WHERE router_mac = ?", (norm,)).fetchone()
    return str(row["label"]) if row else ""


def _upsert_device(
    conn: sqlite3.Connection,
    device_id: str,
    name: str,
    device_type: str,
    platform: str = "",
    status: str = "online",
    location_label: str = "",
    router_mac: str = "",
    battery_percent: Optional[int] = None,
    last_seen_at: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> None:
    seen = last_seen_at or _now_str()
    norm_mac = _normalize_mac(router_mac)
    meta_str = json.dumps(meta or {}, ensure_ascii=False)
    conn.execute(
        """
        INSERT INTO devices (
            device_id, name, device_type, platform, status,
            location_label, router_mac, battery_percent, last_seen_at, meta_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(device_id) DO UPDATE SET
            name = CASE WHEN excluded.name != '' THEN excluded.name ELSE devices.name END,
            device_type = CASE WHEN excluded.device_type != '' THEN excluded.device_type ELSE devices.device_type END,
            platform = CASE WHEN excluded.platform != '' THEN excluded.platform ELSE devices.platform END,
            status = excluded.status,
            location_label = CASE WHEN excluded.location_label != '' THEN excluded.location_label ELSE devices.location_label END,
            router_mac = CASE WHEN excluded.router_mac != '' THEN excluded.router_mac ELSE devices.router_mac END,
            battery_percent = COALESCE(excluded.battery_percent, devices.battery_percent),
            last_seen_at = excluded.last_seen_at,
            meta_json = CASE WHEN excluded.meta_json != '{}' THEN excluded.meta_json ELSE devices.meta_json END
        """,
        (device_id, name, device_type, platform, status, location_label, norm_mac, battery_percent, seen, meta_str),
    )


def _compute_presence(host_ctx: Dict[str, Any], band_connected: bool, idle_threshold: int) -> Dict[str, Any]:
    idle_sec = float(host_ctx.get("idle_sec") or 0.0)
    screen_locked = bool(host_ctx.get("screen_locked"))
    if screen_locked:
        if band_connected:
            return {"state": "away_from_desk_nearby", "label": "已锁屏（人在附近）", "idle_sec": idle_sec, "screen_locked": True}
        return {"state": "away_or_out", "label": "已锁屏且手环离线（可能外出）", "idle_sec": idle_sec, "screen_locked": True}
    if idle_sec >= idle_threshold:
        if band_connected:
            return {"state": "idle_nearby", "label": "电脑空闲（人在附近）", "idle_sec": idle_sec, "screen_locked": False}
        return {"state": "away_or_out", "label": "电脑空闲且手环离线（可能外出）", "idle_sec": idle_sec, "screen_locked": False}
    return {"state": "at_desk", "label": "在电脑前活跃", "idle_sec": idle_sec, "screen_locked": False}


def _is_local_mac_apple_device(raw_dev: str, device_name: str = "", platform: str = "") -> bool:
    rd = (raw_dev or "").strip().lower()
    if rd in ("", "local"):
        return True
    dn = (device_name or "").strip().lower()
    plat = (platform or "").strip().lower()
    host_full = str(_current_host_context.get("hostname") or "").strip().lower()
    host_short = host_full.split(".")[0] if host_full else ""
    if host_short and dn and (dn == host_short or dn == host_full or host_short.replace("-", " ") in dn.replace("’", "'")):
        return True
    if "mac studio" in dn and plat in ("", "macos", "mac"):
        return True
    return False


def _infer_apple_device_kind(device_name: str, platform: str = "") -> Tuple[str, str]:
    hay = f"{device_name} {platform}".lower()
    if "iphone" in hay or "ios" in hay:
        return "phone", "ios"
    if "ipad" in hay:
        return "tablet", "ipados"
    if "watch" in hay:
        return "wearable", "watchos"
    if "mac" in hay:
        return "desktop", "macos"
    return "device", "apple"


_IOS_APP_LABELS: Dict[str, str] = {
    "com.tencent.xin": "微信",
    "com.ss.iphone.ugc.Aweme": "抖音",
    "com.xingin.discover": "小红书",
    "tv.danmaku.bilianime": "Bilibili",
    "com.apple.mobilesafari": "Safari",
    "com.atebits.Tweetie2": "X",
    "com.zhihu.ios": "知乎",
    "com.sina.weibo": "微博",
    "com.alipay.iphoneclient": "支付宝",
    "com.taobao.taobao4iphone": "淘宝",
    "com.netease.cloudmusic": "网易云音乐",
    "com.tencent.QQMusic": "QQ音乐",
    "com.openai.chat": "ChatGPT",
    "com.anthropic.claude": "Claude",
    "com.apple.MobileSMS": "信息",
    "com.apple.mobilephone": "电话",
    "com.apple.Fitness": "健身",
    "com.xiaomi.wearable": "小米运动健康",
    "com.apple.camera": "相机",
    "com.apple.mobileslideshow": "相册",
    "com.apple.mobilenotes": "备忘录",
    "com.tencent.mqq": "QQ",
    "com.google.chrome.ios": "Chrome",
    "com.google.ios.youtube": "YouTube",
    "com.apple.AppStore": "App Store",
    "com.apple.Preferences": "设置",
}
_IOS_APP_LABELS_LOWER: Dict[str, str] = {k.lower(): v for k, v in _IOS_APP_LABELS.items()}


def _ingest_apple_shared_data(conn: sqlite3.Connection, shared: Dict[str, Any]) -> int:
    if not shared or not shared.get("fda_granted"):
        return 0
    cfg = _get_monitor_config(conn)
    today_str = _now_dt().strftime("%Y-%m-%d")
    now_s = _now_str()
    inserted = 0

    # Ensure local Mac isn't double-counted by earlier knowledgeC ingestion
    conn.execute("DELETE FROM telemetry_events WHERE device_id = 'mac-local' AND source = 'apple_knowledge_c'")

    for dev in list(shared.get("rmadmin_devices") or []) + list(shared.get("biome_devices") or []):
        raw_dev = str(dev.get("device_id") or "").strip()
        dev_name = str(dev.get("device_name") or "").strip()
        plat_raw = str(dev.get("platform") or "").strip()
        if not raw_dev or _is_local_mac_apple_device(raw_dev, dev_name, plat_raw):
            continue
        dtype, plat = _infer_apple_device_kind(dev_name, plat_raw)
        dev_id = f"apple-{raw_dev[:12].lower()}"
        _upsert_device(
            conn,
            device_id=dev_id,
            name=dev_name or "iPhone",
            device_type=dtype,
            platform=plat,
            status="synced",
            last_seen_at=now_s,
            meta={"apple_device_id": raw_dev, "model": dev.get("model", "")},
        )

    for item in shared.get("screen_time_today") or []:
        raw_dev = str(item.get("device_id") or "local").strip()
        dev_name = str(item.get("device_name") or "").strip()
        plat_raw = str(item.get("platform") or "").strip()
        bundle_id = str(item.get("bundle_id") or "").strip()
        domain = str(item.get("domain") or "").strip()
        app_token = bundle_id or domain
        dur_sec = int(item.get("duration_sec") or 0)
        if not app_token or dur_sec <= 0:
            continue
        # Skip local Mac Screen Time to avoid double-counting against real-time mac_bridge
        if _is_local_mac_apple_device(raw_dev, dev_name, plat_raw):
            continue

        dtype, plat = _infer_apple_device_kind(dev_name, plat_raw)
        dev_id = f"apple-{raw_dev[:12].lower()}"
        last_at = str(item.get("last_at") or now_s)
        first_at = str(item.get("first_at") or f"{today_str} 00:00:00")
        _upsert_device(
            conn,
            device_id=dev_id,
            name=dev_name or "iPhone / Apple 设备",
            device_type=dtype,
            platform=plat,
            status="synced",
            last_seen_at=last_at,
            meta={"apple_device_id": raw_dev},
        )
        friendly = _IOS_APP_LABELS_LOWER.get(bundle_id.lower(), "") if bundle_id else ""
        short_name = friendly or domain or (bundle_id.split(".")[-1] if "." in bundle_id else bundle_id)
        cat, label = _classify_mac_app(short_name, bundle_id, cfg, tab_url=f"https://{domain}" if domain else "")
        src_tag = str(item.get("source") or "knowledge_c")
        ev_id = f"st_{src_tag}_{dev_id}_{first_at}_{app_token}"
        cur = conn.execute(
            """
            INSERT INTO telemetry_events (
                event_id, device_id, source, event_type, app_name, bundle_id,
                detail, category, location_label, started_at, ended_at, duration_sec, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO UPDATE SET
                ended_at = excluded.ended_at,
                duration_sec = excluded.duration_sec,
                payload_json = excluded.payload_json
            """,
            (
                ev_id,
                dev_id,
                f"apple_{src_tag}",
                "app_usage",
                label or app_token,
                bundle_id,
                f"Screen Time ({round(dur_sec / 60, 1)}m)",
                cat,
                "",
                first_at,
                last_at,
                dur_sec,
                json.dumps(item, ensure_ascii=False),
            ),
        )
        if cur.rowcount > 0:
            inserted += 1
    conn.commit()
    return inserted


def _parse_ts_safe(ts: str) -> Optional[datetime.datetime]:
    if not ts:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(ts[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.datetime.fromisoformat(ts.replace("Z", "+00:00")).replace(tzinfo=None)
    except Exception:
        return None


def _rebuild_daily_timeline(conn: sqlite3.Connection, date_str: str) -> Dict[str, Any]:
    day_prefix = f"{date_str}%"
    te_rows = conn.execute(
        """
        SELECT * FROM telemetry_events
        WHERE started_at LIKE ? AND event_type != 'health'
        ORDER BY started_at ASC, id ASC
        """,
        (day_prefix,),
    ).fetchall()

    earliest_te_ts: Optional[str] = None
    for r in te_rows:
        if r["event_type"] in ("app_usage", "idle", "screen_lock"):
            earliest_te_ts = r["started_at"]
            break

    if earliest_te_ts:
        aa_rows = conn.execute(
            "SELECT * FROM app_activity WHERE created_at LIKE ? AND created_at < ? ORDER BY created_at ASC, id ASC",
            (day_prefix, earliest_te_ts),
        ).fetchall()
    else:
        aa_rows = conn.execute(
            "SELECT * FROM app_activity WHERE created_at LIKE ? ORDER BY created_at ASC, id ASC",
            (day_prefix,),
        ).fetchall()

    raw_items: List[Dict[str, Any]] = []
    for r in aa_rows:
        end_dt = _parse_ts_safe(r["created_at"])
        if end_dt is None:
            continue
        dur = max(1, int(r["duration_sec"] or 10))
        start_dt = end_dt - datetime.timedelta(seconds=dur)
        raw_items.append(
            {
                "device_id": "mac-local",
                "event_type": "app_usage",
                "state": str(r["category"] or "neutral"),
                "title": str(r["app_name"] or ""),
                "detail": str(r["bundle_id"] or ""),
                "location_label": "",
                "start_dt": start_dt,
                "end_dt": end_dt,
                "duration_sec": dur,
            }
        )

    for r in te_rows:
        s_dt = _parse_ts_safe(r["started_at"])
        e_dt = _parse_ts_safe(r["ended_at"]) or s_dt
        if s_dt is None or e_dt is None:
            continue
        if e_dt < s_dt:
            e_dt = s_dt
        ev_type = str(r["event_type"] or "app_usage")
        if ev_type in ("idle", "screen_lock"):
            state = "idle_or_away"
            title = "已锁屏" if ev_type == "screen_lock" else "电脑空闲"
        else:
            state = str(r["category"] or ev_type or "neutral")
            title = str(r["app_name"] or ev_type)
        dur = int(r["duration_sec"] or max(1, int((e_dt - s_dt).total_seconds())))
        raw_items.append(
            {
                "device_id": str(r["device_id"] or "mac-local"),
                "event_type": ev_type,
                "state": state,
                "title": title,
                "detail": str(r["detail"] or ""),
                "location_label": str(r["location_label"] or ""),
                "start_dt": s_dt,
                "end_dt": e_dt,
                "duration_sec": dur,
            }
        )

    raw_items.sort(key=lambda x: (x["start_dt"], x["end_dt"]))

    # Multi-device arbitration: non-Mac active app_usage suppresses overlapping Mac idle/screen_lock
    non_mac_active = [
        (it["start_dt"], it["end_dt"])
        for it in raw_items
        if it["device_id"] != "mac-local" and it["event_type"] == "app_usage"
    ]
    filtered_items: List[Dict[str, Any]] = []
    for it in raw_items:
        if it["device_id"] == "mac-local" and it["state"] == "idle_or_away" and non_mac_active:
            suppressed = any(s <= it["end_dt"] and e >= it["start_dt"] for s, e in non_mac_active)
            if suppressed:
                continue
        filtered_items.append(it)

    segments: List[Dict[str, Any]] = []
    for it in filtered_items:
        if segments:
            prev = segments[-1]
            gap = (it["start_dt"] - prev["end_dt"]).total_seconds()
            max_gap = 180 if it["state"] == "idle_or_away" else 120
            if (
                prev["primary_device"] == it["device_id"]
                and prev["state"] == it["state"]
                and prev["title"] == it["title"]
                and prev["location_label"] == it["location_label"]
                and gap <= max_gap
            ):
                if it["end_dt"] > prev["end_dt"]:
                    prev["end_dt"] = it["end_dt"]
                prev["duration_sec"] = max(
                    prev["duration_sec"] + it["duration_sec"],
                    int((prev["end_dt"] - prev["start_dt"]).total_seconds()),
                )
                if it["detail"] and not prev["detail"]:
                    prev["detail"] = it["detail"]
                continue
        segments.append(
            {
                "date_str": date_str,
                "start_dt": it["start_dt"],
                "end_dt": it["end_dt"],
                "duration_sec": max(1, it["duration_sec"]),
                "primary_device": it["device_id"],
                "state": it["state"],
                "title": it["title"],
                "detail": it["detail"],
                "location_label": it["location_label"],
                "confidence": 1.0,
            }
        )

    # Enrich with overlapping health snapshots and focus sessions
    snaps = conn.execute(
        "SELECT created_at, steps, heart_rate_bpm, battery_percent FROM health_snapshots WHERE created_at LIKE ? ORDER BY created_at ASC",
        (day_prefix,),
    ).fetchall()
    parsed_snaps = [(dt, dict(s)) for s in snaps if (dt := _parse_ts_safe(s["created_at"])) is not None]

    focus_rows = conn.execute(
        "SELECT title, started_at, ends_at FROM focus_sessions WHERE started_at LIKE ? OR ends_at LIKE ?",
        (day_prefix, day_prefix),
    ).fetchall()
    parsed_focus = [
        (s_dt, e_dt, str(f["title"] or ""))
        for f in focus_rows
        if (s_dt := _parse_ts_safe(f["started_at"])) is not None and (e_dt := _parse_ts_safe(f["ends_at"])) is not None
    ]

    summary_by_state: Dict[str, float] = {}
    summary_by_device: Dict[str, float] = {}
    summary_by_location: Dict[str, float] = {}

    conn.execute("DELETE FROM activity_segments WHERE date_str = ?", (date_str,))
    out_segments: List[Dict[str, Any]] = []
    for seg in segments:
        s_str = seg["start_dt"].strftime("%Y-%m-%d %H:%M:%S")
        e_str = seg["end_dt"].strftime("%Y-%m-%d %H:%M:%S")
        dur = int(seg["duration_sec"])
        mins = round(dur / 60, 1)

        hrs = [
            int(s["heart_rate_bpm"])
            for dt, s in parsed_snaps
            if seg["start_dt"] <= dt <= seg["end_dt"] and s.get("heart_rate_bpm")
        ]
        step_vals = [
            int(s["steps"])
            for dt, s in parsed_snaps
            if seg["start_dt"] <= dt <= seg["end_dt"] and s.get("steps") is not None
        ]
        focus_titles = [
            ft for fs, fe, ft in parsed_focus if fs <= seg["end_dt"] and fe >= seg["start_dt"] and ft
        ]
        meta: Dict[str, Any] = {}
        if hrs:
            meta["avg_hr"] = round(sum(hrs) / len(hrs))
        if len(step_vals) >= 2:
            meta["steps_delta"] = max(0, step_vals[-1] - step_vals[0])
        if focus_titles:
            meta["focus_task"] = focus_titles[0]

        conn.execute(
            """
            INSERT INTO activity_segments (
                date_str, started_at, ended_at, duration_sec, primary_device,
                state, title, detail, location_label, confidence, meta_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                date_str,
                s_str,
                e_str,
                dur,
                seg["primary_device"],
                seg["state"],
                seg["title"],
                seg["detail"],
                seg["location_label"],
                seg["confidence"],
                json.dumps(meta, ensure_ascii=False),
            ),
        )
        summary_by_state[seg["state"]] = round(summary_by_state.get(seg["state"], 0.0) + mins, 1)
        summary_by_device[seg["primary_device"]] = round(summary_by_device.get(seg["primary_device"], 0.0) + mins, 1)
        loc_key = seg["location_label"] or "未标记地点"
        summary_by_location[loc_key] = round(summary_by_location.get(loc_key, 0.0) + mins, 1)
        out_segments.append(
            {
                "date_str": date_str,
                "started_at": s_str,
                "ended_at": e_str,
                "duration_sec": dur,
                "duration_min": mins,
                "primary_device": seg["primary_device"],
                "state": seg["state"],
                "title": seg["title"],
                "detail": seg["detail"],
                "location_label": seg["location_label"],
                "meta": meta,
            }
        )
    conn.commit()
    return {
        "date": date_str,
        "segment_count": len(out_segments),
        "segments": out_segments,
        "summary_by_state": summary_by_state,
        "summary_by_device": summary_by_device,
        "summary_by_location": summary_by_location,
    }


def _build_current_context(conn: sqlite3.Connection) -> Dict[str, Any]:
    now_dt = _now_dt()
    today_prefix = now_dt.strftime("%Y-%m-%d")
    cfg = _get_monitor_config(conn)
    idle_threshold = max(30, int(cfg.get("mac_idle_threshold_sec", 180)))
    net = _current_host_context.get("network") or {}
    router_mac = _normalize_mac(str(net.get("router_mac") or ""))
    location_label = _resolve_place_label(conn, router_mac) if router_mac else ""
    presence = _compute_presence(_current_host_context, band_manager.connected, idle_threshold)

    snap = conn.execute("SELECT * FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    snap_d = dict(snap) if snap else {}
    health_ov = _get_health_overview(conn, days=7, limit=40)
    h_latest = health_ov.get("latest") or {}
    cached_stats = (_cached_sync_state or {}).get("stats") or {}
    cached_bat = (_cached_sync_state or {}).get("battery") or {}

    active_focus = conn.execute(
        "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
    ).fetchone()

    dev_rows = conn.execute("SELECT * FROM devices ORDER BY last_seen_at DESC").fetchall()
    devices_out = []
    for d in dev_rows:
        item = dict(d)
        try:
            item["meta"] = json.loads(item.pop("meta_json", "{}") or "{}")
        except Exception:
            item["meta"] = {}
        devices_out.append(item)

    aa_rows = conn.execute(
        "SELECT category, SUM(duration_sec) AS secs FROM app_activity WHERE created_at LIKE ? GROUP BY category",
        (f"{today_prefix}%",),
    ).fetchall()
    aa_map = {r["category"]: int(r["secs"] or 0) for r in aa_rows}
    idle_row = conn.execute(
        "SELECT SUM(duration_sec) AS secs FROM telemetry_events WHERE started_at LIKE ? AND event_type IN ('idle', 'screen_lock')",
        (f"{today_prefix}%",),
    ).fetchone()
    idle_secs = int((idle_row["secs"] if idle_row else 0) or 0)

    return {
        "local_time": _now_str(),
        "presence": presence,
        "location_label": location_label,
        "router_mac": router_mac,
        "mac": {
            "app_name": _current_mac_app.get("app_name", ""),
            "bundle_id": _current_mac_app.get("bundle_id", ""),
            "display_label": _current_mac_app.get("display_label", ""),
            "tab_title": _current_mac_app.get("tab_title", ""),
            "tab_url": _current_mac_app.get("tab_url", ""),
            "category": _current_mac_app.get("category", "neutral"),
            "status": _current_mac_app.get("status", "active"),
            "idle_sec": float(_current_host_context.get("idle_sec") or 0.0),
            "screen_locked": bool(_current_host_context.get("screen_locked")),
            "power": _current_host_context.get("power") or {},
            "network": net,
            "hostname": _current_host_context.get("hostname", ""),
            "model": _current_host_context.get("model", ""),
            "updated_at": _current_host_context.get("updated_at") or _current_mac_app.get("updated_at", ""),
        },
        "band": {
            "connected": band_manager.connected,
            "battery_percent": snap_d.get("battery_percent") if snap_d.get("battery_percent") is not None else cached_bat.get("level_percent"),
            "charging": bool(snap_d.get("charging") if snap_d else cached_bat.get("charging")),
            "steps": snap_d.get("steps") if snap_d.get("steps") is not None else cached_stats.get("steps"),
            "calories": snap_d.get("calories") if snap_d.get("calories") is not None else cached_stats.get("calories"),
            "heart_rate_bpm": snap_d.get("heart_rate_bpm") if snap_d.get("heart_rate_bpm") is not None else (cached_stats.get("heart_rate_bpm") or h_latest.get("heart_rate_bpm")),
            "standing_hours": snap_d.get("standing_hours") if snap_d.get("standing_hours") is not None else cached_stats.get("standing_hours"),
            "spo2_percent": snap_d.get("spo2_percent") if snap_d.get("spo2_percent") is not None else h_latest.get("spo2_percent"),
            "stress_score": snap_d.get("stress_score") if snap_d.get("stress_score") is not None else h_latest.get("stress_score"),
            "latest_sleep": health_ov.get("latest_sleep"),
            "snapshot_at": snap_d.get("created_at", ""),
        },
        "active_focus": _format_focus_session(active_focus),
        "focus_mode": _cached_apple_shared.get("focus_mode"),
        "apple_shared_ready": {
            "fda_granted": bool(_cached_apple_shared.get("fda_granted")),
            "readable": _cached_apple_shared.get("readable") or {},
        },
        "devices": devices_out,
        "today_totals": {
            "focus_minutes": round(aa_map.get("focus", 0) / 60, 1),
            "distraction_minutes": round(aa_map.get("distraction", 0) / 60, 1),
            "neutral_minutes": round(aa_map.get("neutral", 0) / 60, 1),
            "idle_minutes": round(idle_secs / 60, 1),
        },
    }


async def _routine_scheduler_loop() -> None:
    while True:
        try:
            now = _now_dt()
            hhmm = now.strftime("%H:%M")
            today = now.strftime("%Y-%m-%d")
            conn = _db()
            try:
                due_rows = conn.execute(
                    "SELECT * FROM routines WHERE enabled = 1 AND time = ? AND (last_fired_date IS NULL OR last_fired_date != ?)",
                    (hhmm, today),
                ).fetchall()
            finally:
                conn.close()

            for row in due_rows:
                if not _routine_matches_day(row["mode"], now):
                    continue
                try:
                    await _fire_routine(row, source="scheduler")
                    conn2 = _db()
                    try:
                        if row["mode"] == "once":
                            conn2.execute(
                                "UPDATE routines SET last_fired_date = ?, enabled = 0 WHERE id = ?",
                                (today, row["id"]),
                            )
                        else:
                            conn2.execute(
                                "UPDATE routines SET last_fired_date = ? WHERE id = ?",
                                (today, row["id"]),
                            )
                        conn2.commit()
                    finally:
                        conn2.close()
                except Exception as exc:
                    log_action("scheduler", f"routine:{row['time']} {row['title']}", "error", str(exc))
        except Exception as exc:
            log_action("scheduler", "loop", "error", str(exc))
        await asyncio.sleep(20)


async def _agent_supervisor_loop() -> None:
    global _last_poll_attempt_at, _current_mac_app, _current_host_context, _distraction_streak_sec, _last_hud_sync_at
    global _cached_apple_shared, _last_apple_shared_sync_at
    await asyncio.sleep(5)
    last_sse_app_push: Optional[datetime.datetime] = None
    last_health_file_sync_at: Optional[datetime.datetime] = None
    while True:
        try:
            now = _now_dt()
            now_s = now.strftime("%Y-%m-%d %H:%M:%S")
            start_10s = (now - datetime.timedelta(seconds=10)).strftime("%Y-%m-%d %H:%M:%S")
            pending_alerts: List[Dict[str, str]] = []
            mac_poll_enabled = True
            rpk_sync_alert: Optional[str] = None
            exited_deep_focus_auto = False
            new_cfg_auto: Optional[Dict[str, Any]] = None

            conn = _db()
            try:
                cfg = _get_monitor_config(conn)
                mac_poll_enabled = bool(cfg.get("mac_monitor_enabled", True))
                active_focus = conn.execute(
                    "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
                ).fetchone()
            finally:
                conn.close()

            # 1. Mac active window + host context (idle / lock / power / network fingerprint)
            apple_shared_refreshed = False
            if mac_poll_enabled:
                try:
                    async with BridgeClient() as client:
                        win = await client.get_host_context()
                        if not win.get("ok") and "unknown_cmd" in str(win.get("error", "")):
                            win = await client.get_active_window()
                        if _last_apple_shared_sync_at is None or (now - _last_apple_shared_sync_at).total_seconds() >= 300:
                            _last_apple_shared_sync_at = now
                            try:
                                shared = await client.get_apple_shared_status()
                                if shared.get("ok"):
                                    _cached_apple_shared = shared
                                    apple_shared_refreshed = True
                            except Exception as exc:
                                log_action("agent_supervisor", "apple_shared_sync", "error", str(exc))
                    if win.get("ok"):
                        app_name = str(win.get("app_name") or "")
                        bundle_id = str(win.get("bundle_id") or "")
                        tab_title = str(win.get("tab_title") or "")
                        tab_url = str(win.get("tab_url") or "")
                        idle_sec = float(win.get("idle_sec") or 0.0)
                        screen_locked = bool(win.get("screen_locked"))
                        power_info = win.get("power") if isinstance(win.get("power"), dict) else {}
                        net_info = win.get("network") if isinstance(win.get("network"), dict) else {}
                        router_mac = _normalize_mac(str(net_info.get("router_mac") or ""))
                        hostname = str(win.get("hostname") or "")
                        model = str(win.get("model") or "")
                        idle_threshold = max(30, int(cfg.get("mac_idle_threshold_sec", 180)))
                        is_idle = screen_locked or (idle_sec >= idle_threshold)
                        mac_status = "locked" if screen_locked else ("idle" if is_idle else "active")

                        _current_host_context = {
                            "idle_sec": idle_sec,
                            "screen_locked": screen_locked,
                            "power": power_info,
                            "network": {**net_info, "router_mac": router_mac},
                            "hostname": hostname,
                            "model": model,
                            "updated_at": now_s,
                        }

                        cat, display_label = _classify_mac_app(app_name, bundle_id, cfg, tab_title=tab_title, tab_url=tab_url)
                        conn_a = _db()
                        location_label = ""
                        try:
                            location_label = _resolve_place_label(conn_a, router_mac) if router_mac else ""
                            _upsert_device(
                                conn_a,
                                device_id="mac-local",
                                name=hostname or "Mac",
                                device_type="desktop",
                                platform="macos",
                                status=mac_status,
                                location_label=location_label,
                                router_mac=router_mac,
                                battery_percent=power_info.get("battery_percent"),
                                last_seen_at=now_s,
                                meta={"model": model, "idle_sec": idle_sec, "screen_locked": screen_locked, "interface": net_info.get("interface", "")},
                            )
                            _upsert_device(
                                conn_a,
                                device_id="band-mi9pro",
                                name="小米手环 9 Pro",
                                device_type="wearable",
                                platform="xiaomi_band",
                                status="online" if band_manager.connected else "offline",
                                location_label=location_label if band_manager.connected else "",
                                last_seen_at=now_s if band_manager.connected else (band_manager.last_connected_at or now_s),
                            )
                            if apple_shared_refreshed and _cached_apple_shared.get("fda_granted") and (
                                _cached_apple_shared.get("screen_time_today")
                                or _cached_apple_shared.get("rmadmin_devices")
                                or _cached_apple_shared.get("biome_devices")
                            ):
                                _ingest_apple_shared_data(conn_a, _cached_apple_shared)

                            if is_idle:
                                ev_type = "screen_lock" if screen_locked else "idle"
                                ev_title = "锁屏" if screen_locked else "电脑空闲"
                                conn_a.execute(
                                    """
                                    INSERT INTO telemetry_events (
                                        event_id, device_id, source, event_type, app_name, bundle_id,
                                        detail, category, location_label, started_at, ended_at, duration_sec, payload_json
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        f"mac_{ev_type}_{now_s}",
                                        "mac-local",
                                        "mac_bridge",
                                        ev_type,
                                        ev_title,
                                        "",
                                        f"idle={round(idle_sec)}s",
                                        "idle",
                                        location_label,
                                        start_10s,
                                        now_s,
                                        10,
                                        json.dumps({"idle_sec": idle_sec, "screen_locked": screen_locked}, ensure_ascii=False),
                                    ),
                                )
                            elif display_label:
                                conn_a.execute(
                                    "INSERT INTO app_activity (created_at, app_name, bundle_id, category, duration_sec) VALUES (?, ?, ?, ?, 10)",
                                    (now_s, display_label, bundle_id, cat),
                                )
                                conn_a.execute(
                                    """
                                    INSERT INTO telemetry_events (
                                        event_id, device_id, source, event_type, app_name, bundle_id,
                                        detail, category, location_label, started_at, ended_at, duration_sec, payload_json
                                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        f"mac_app_{now_s}",
                                        "mac-local",
                                        "mac_bridge",
                                        "app_usage",
                                        display_label,
                                        bundle_id,
                                        (tab_title or tab_url)[:240],
                                        cat,
                                        location_label,
                                        start_10s,
                                        now_s,
                                        10,
                                        json.dumps({"app_name": app_name, "tab_title": tab_title, "tab_url": tab_url}, ensure_ascii=False),
                                    ),
                                )
                            conn_a.commit()
                        finally:
                            conn_a.close()

                        changed = (
                            display_label != _current_mac_app.get("display_label")
                            or cat != _current_mac_app.get("category")
                            or mac_status != _current_mac_app.get("status")
                        )
                        _current_mac_app = {
                            "app_name": app_name,
                            "bundle_id": bundle_id,
                            "tab_title": tab_title,
                            "tab_url": tab_url,
                            "display_label": display_label,
                            "category": cat,
                            "status": mac_status,
                            "idle_sec": idle_sec,
                            "screen_locked": screen_locked,
                            "location_label": location_label,
                            "updated_at": now_s,
                        }
                        if is_idle:
                            _distraction_streak_sec = 0
                        elif active_focus is not None and cat == "distraction":
                            _distraction_streak_sec += 10
                            grace_sec = max(10, int(cfg.get("distraction_grace_sec", 30)))
                            cd_min = max(2, int(cfg.get("alert_cooldown_min", 15)) // 3)
                            if _distraction_streak_sec >= grace_sec and _can_fire_rule("mac_distraction", cd_min):
                                pending_alerts.append(
                                    {
                                        "level": "urgent" if active_focus["strictness"] == "strict" else "normal",
                                        "title": f"摸鱼预警：{display_label}",
                                        "message": f"专注「{active_focus['title']}」期间已连续在 {display_label} 停留 {_distraction_streak_sec} 秒，请回到学习界面！",
                                    }
                                )
                        else:
                            _distraction_streak_sec = 0
                        if changed or last_sse_app_push is None or (now - last_sse_app_push).total_seconds() >= 30:
                            last_sse_app_push = now
                            _broadcast_event(
                                "activity_update",
                                {**_current_mac_app, "distraction_streak_sec": _distraction_streak_sec},
                            )
                except Exception:
                    pass

            conn = _db()
            try:
                cfg = _get_monitor_config(conn)
                if cfg.get("study_supervision_enabled", True):
                    active_focus = conn.execute(
                        "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                    if active_focus is not None:
                        ends_dt = datetime.datetime.strptime(active_focus["ends_at"], "%Y-%m-%d %H:%M:%S")
                        if now >= ends_dt:
                            conn.execute(
                                "UPDATE focus_sessions SET status = 'completed', checkin_pending_since = '' WHERE id = ?",
                                (active_focus["id"],),
                            )
                            conn.commit()
                            if cfg.get("active_scene") == "deep_focus":
                                new_cfg_auto = _save_monitor_config(
                                    conn, {"active_scene": "daily", "distraction_grace_sec": 45}
                                )
                                exited_deep_focus_auto = True
                            _broadcast_event("focus_update", {"session": None, "reason": "completed"})
                            rpk_sync_alert = "专注阶段已完成！"
                            lvl = "urgent" if active_focus["strictness"] == "strict" else "normal"
                            pending_alerts.append(
                                {
                                    "level": lvl,
                                    "title": "专注阶段完成！",
                                    "message": f"「{active_focus['title']}」已完成 {active_focus['planned_minutes']} 分钟，记得休息与复盘。",
                                }
                            )
                        elif int(active_focus["checkin_interval_min"]) > 0:
                            pending_since = active_focus["checkin_pending_since"] or ""
                            if not pending_since and active_focus["next_checkin_at"]:
                                nxt_dt = datetime.datetime.strptime(
                                    active_focus["next_checkin_at"], "%Y-%m-%d %H:%M:%S"
                                )
                                if now >= nxt_dt:
                                    conn.execute(
                                        "UPDATE focus_sessions SET checkin_pending_since = ?, alert_count = alert_count + 1 WHERE id = ?",
                                        (now_s, active_focus["id"]),
                                    )
                                    conn.commit()
                                    _broadcast_event(
                                        "focus_update",
                                        {"session": _format_focus_session(conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (active_focus["id"],)).fetchone())},
                                    )
                                    rpk_sync_alert = "⏰ 请点「打卡」确认学习"
                                    pending_alerts.append(
                                        {
                                            "level": "normal",
                                            "title": "学习监督打卡",
                                            "message": f"正在监督「{active_focus['title']}」，请在 {active_focus['grace_minutes']} 分钟内打卡（手环音乐点播放即可）！",
                                        }
                                    )
                            elif pending_since:
                                p_dt = datetime.datetime.strptime(pending_since, "%Y-%m-%d %H:%M:%S")
                                grace_sec = max(1, int(active_focus["grace_minutes"])) * 60
                                if (now - p_dt).total_seconds() >= grace_sec:
                                    missed = int(active_focus["missed_checkins"]) + 1
                                    conn.execute(
                                        """
                                        UPDATE focus_sessions
                                        SET missed_checkins = ?, alert_count = alert_count + 1, checkin_pending_since = ?
                                        WHERE id = ?
                                        """,
                                        (missed, now_s, active_focus["id"]),
                                    )
                                    conn.commit()
                                    _broadcast_event(
                                        "focus_update",
                                        {"session": _format_focus_session(conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (active_focus["id"],)).fetchone())},
                                    )
                                    lvl = (
                                        "urgent"
                                        if active_focus["strictness"] == "strict" or missed >= 2
                                        else "normal"
                                    )
                                    pending_alerts.append(
                                        {
                                            "level": lvl,
                                            "title": "监督报警：走神/超时未打卡",
                                            "message": f"「{active_focus['title']}」已连续 {missed} 次未打卡，请立即回到学习状态！",
                                        }
                                    )

                    task_rows = conn.execute(
                        "SELECT * FROM study_tasks WHERE status IN ('pending', 'active') AND deadline != '' AND overdue_alerted = 0"
                    ).fetchall()
                    for tr in task_rows:
                        try:
                            dl_dt = _parse_dt(tr["deadline"])
                        except ValueError:
                            continue
                        if now >= dl_dt:
                            conn.execute(
                                "UPDATE study_tasks SET status = 'overdue', overdue_alerted = 1 WHERE id = ?",
                                (tr["id"],),
                            )
                            conn.commit()
                            lvl = "urgent" if tr["strictness"] == "strict" else "normal"
                            pending_alerts.append(
                                {
                                    "level": lvl,
                                    "title": "学习任务逾期报警",
                                    "message": f"任务「{tr['title']}」已超过截止时间（{tr['deadline']}），请立即处理！",
                                }
                            )

                should_poll = False
                if (
                    (now - _startup_dt).total_seconds() >= 30
                    and cfg.get("monitor_enabled", True)
                    and os.environ.get("BAND_UUID")
                    and os.environ.get("BAND_AUTH_KEY")
                ):
                    if _last_poll_attempt_at is None or (now - _last_poll_attempt_at).total_seconds() >= 120:
                        last_snap = conn.execute(
                            "SELECT created_at FROM health_snapshots ORDER BY id DESC LIMIT 1"
                        ).fetchone()
                        interval_sec = max(1, int(cfg.get("monitor_interval_min", 15))) * 60
                        if last_snap is None:
                            should_poll = True
                        else:
                            last_dt = datetime.datetime.strptime(last_snap["created_at"], "%Y-%m-%d %H:%M:%S")
                            if (now - last_dt).total_seconds() >= interval_sec:
                                should_poll = True
            finally:
                conn.close()

            if exited_deep_focus_auto:
                if band_manager.connected:
                    with contextlib.suppress(Exception):
                        await band_manager.run(lambda band: band.set_dnd(False))
                _broadcast_event("scene_update", {"scene": "daily", "config": new_cfg_auto, "dnd_enabled": False})
                log_action("agent_supervisor", "scene:daily", "ok", "专注完成自动切回日常办公，手环勿扰已关闭")

            for al in pending_alerts:
                try:
                    await _alert_band(al["title"], al["message"], level=al["level"], source="agent_supervisor")
                    _broadcast_event("alert_fired", al)
                    if rpk_sync_alert is None:
                        rpk_sync_alert = al["title"]
                except Exception as exc:
                    log_action("agent_supervisor", "alert_send", "error", str(exc))

            if rpk_sync_alert is not None:
                await _push_focus_music_hud()
                asyncio.create_task(_sync_rpk_state_bg(alert_text=rpk_sync_alert))

            # Refresh Music HUD every ~60s while focus is active
            if (
                active_focus is not None
                and cfg.get("music_hud_enabled", True)
                and band_manager.connected
                and not ble_lock.locked()
                and (_last_hud_sync_at is None or (now - _last_hud_sync_at).total_seconds() >= 60)
            ):
                _last_hud_sync_at = now
                await _push_focus_music_hud()

            # Periodic weather auto-sync every 60 minutes when band is connected
            if (
                cfg.get("weather_auto_sync", True)
                and band_manager.connected
                and not ble_lock.locked()
                and (_last_weather_sync_at is None or (now - _last_weather_sync_at).total_seconds() >= 3600)
            ):
                with contextlib.suppress(Exception):
                    await _sync_weather_to_band(source="agent_supervisor")

            if should_poll and not ble_lock.locked():
                _last_poll_attempt_at = now
                try:
                    async def _poll(band: MiBandV2Session) -> tuple[Dict[str, Any], Dict[str, Any]]:
                        bat = await band.get_battery()
                        stats = await band.get_realtime_stats(wait_sec=18.0, fast=False)
                        return bat, stats

                    bat, stats = await band_manager.run(_poll)
                    conn2 = _db()
                    try:
                        cfg2 = _get_monitor_config(conn2)
                        snap = _save_health_snapshot(conn2, bat, stats)
                        if snap is not None:
                            log_action(
                                "agent_supervisor",
                                "auto_collect",
                                "ok",
                                f"bat={snap.get('battery_percent')}% steps={snap.get('steps')} hr={snap.get('heart_rate_bpm')}",
                            )
                            _broadcast_event("snapshot_saved", snap)
                            anomalies = _evaluate_snapshot_anomalies(conn2, snap, cfg2)
                        else:
                            anomalies = []
                    finally:
                        conn2.close()
                    for an in anomalies:
                        await _alert_band(an["title"], an["message"], level=an["level"], source="agent_supervisor")
                        _broadcast_event("alert_fired", an)
                except Exception as exc:
                    log_action("agent_supervisor", "auto_collect", "error", str(exc))

            # Gentle hourly health file sync (SpO2, stress, sleep, daily HR) when band is connected
            if (
                band_manager.connected
                and not ble_lock.locked()
                and (last_health_file_sync_at is None or (now - last_health_file_sync_at).total_seconds() >= 3600)
            ):
                last_health_file_sync_at = now
                try:
                    sync_res = await band_manager.run(
                        lambda band: band.sync_health_files(include_past=False, max_files=8, keep_on_device=True)
                    )
                    conn3 = _db()
                    try:
                        saved = _save_synced_health_data(conn3, sync_res)
                        ov = _get_health_overview(conn3, days=7, limit=200)
                    finally:
                        conn3.close()
                    _broadcast_event("health_synced", {"saved": saved, "overview": ov})
                except Exception:
                    pass
        except Exception as exc:
            log_action("agent_supervisor", "loop", "error", str(exc))
        await asyncio.sleep(10)


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    t1 = asyncio.create_task(_routine_scheduler_loop())
    t2 = asyncio.create_task(_agent_supervisor_loop())
    try:
        yield
    finally:
        for t in (t1, t2):
            t.cancel()
        for t in (t1, t2):
            with contextlib.suppress(BaseException):
                await t
        await band_manager.close()


app = FastAPI(title="Person Evoke", lifespan=lifespan)


class VibrateReq(BaseModel):
    duration_sec: float = 2.0


class NotifyReq(BaseModel):
    title: str
    message: str
    app_name: str = "Person Evoke"
    level: str = "gentle"


class ScreenOnReq(BaseModel):
    enabled: bool


class NotifSettingsReq(BaseModel):
    wake_screen: bool = True
    only_when_worn: bool = False
    only_when_phone_locked: bool = False


class AlarmReq(BaseModel):
    time: str
    label: str = "闹钟"
    mode: str = "everyday"
    week_days: int = 0
    enabled: bool = True


class ReminderReq(BaseModel):
    date: str
    time: str
    title: str
    mode: str = "once"
    repeat_flags: Optional[int] = None


class CalendarEventReq(BaseModel):
    title: str
    description: str = ""
    location: str = ""
    start_time: str
    end_time: str
    all_day: bool = False
    notify_minutes_before: int = 10
    enabled: bool = True


class BatchTextReq(BaseModel):
    content: str
    replace_existing: bool = False


class SedentaryReq(BaseModel):
    on: bool
    start_time: str = "09:00"
    end_time: str = "18:30"
    no_disturb_lunch: bool = True
    lunch_start: str = "12:00"
    lunch_end: str = "14:00"
    stretch_guide: Optional[int] = None


class RoutineReq(BaseModel):
    time: str
    title: str
    message: str = ""
    mode: str = "everyday"
    vibrate: bool = False
    enabled: bool = True


class MonitorConfigReq(BaseModel):
    monitor_enabled: Optional[bool] = None
    monitor_interval_min: Optional[int] = None
    battery_low_threshold: Optional[int] = None
    hr_high_threshold: Optional[int] = None
    hr_low_threshold: Optional[int] = None
    sedentary_alert_min: Optional[int] = None
    active_hours_start: Optional[str] = None
    active_hours_end: Optional[str] = None
    study_supervision_enabled: Optional[bool] = None
    alert_cooldown_min: Optional[int] = None
    mac_monitor_enabled: Optional[bool] = None
    mac_idle_threshold_sec: Optional[int] = None
    focus_whitelist: Optional[str] = None
    distraction_blacklist: Optional[str] = None
    focus_url_whitelist: Optional[str] = None
    distraction_url_blacklist: Optional[str] = None
    distraction_grace_sec: Optional[int] = None
    music_hud_enabled: Optional[bool] = None
    weather_city: Optional[str] = None
    weather_lat: Optional[float] = None
    weather_lon: Optional[float] = None
    weather_auto_sync: Optional[bool] = None
    active_scene: Optional[str] = None


class DndReq(BaseModel):
    enabled: bool


class HealthConfigReq(BaseModel):
    spo2_mode: Optional[int] = None
    spo2_alarm_low_enabled: Optional[bool] = None
    spo2_alarm_low_threshold: Optional[int] = None
    stress_all_day: Optional[bool] = None
    stress_relax_reminder: Optional[bool] = None
    hr_enabled: Optional[bool] = None
    hr_interval: Optional[int] = None
    hr_advanced_sleep: Optional[bool] = None
    hr_alarm_high_enabled: Optional[bool] = None
    hr_alarm_high_threshold: Optional[int] = None
    hr_alarm_low_enabled: Optional[bool] = None
    hr_alarm_low_threshold: Optional[int] = None


class MusicHudReq(BaseModel):
    state: int = 1
    track: str = "Person Evoke"
    artist: str = "Agent 在线"
    volume: int = 80
    notify_screen: bool = False


class WeatherSyncReq(BaseModel):
    city: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None


class SceneApplyReq(BaseModel):
    scene: str


class AgentCommandReq(BaseModel):
    text: str


class RpkInstallReq(BaseModel):
    base64_rpk: Optional[str] = None


class RpkSendReq(BaseModel):
    app_id: str = RPK_APP_ID
    payload: Optional[Dict[str, Any]] = None
    sync_state: bool = True
    launch: bool = True
    sync_connected: bool = True


class IcsImportReq(BaseModel):
    content: str
    sync_to_band: bool = True


class StudyTaskReq(BaseModel):
    title: str
    subject: str = "通用学习"
    planned_minutes: int = 45
    scheduled_time: str = ""
    deadline: str = ""
    strictness: str = "normal"
    status: str = "pending"


class FocusStartReq(BaseModel):
    task_id: Optional[int] = None
    title: str = "深度专注学习"
    planned_minutes: int = 45
    checkin_interval_min: int = 20
    grace_minutes: int = 3
    strictness: str = "normal"


class FocusStopReq(BaseModel):
    status: str = "completed"
    mark_task_completed: bool = False


class PlaceRuleReq(BaseModel):
    router_mac: Optional[str] = None
    label: str
    note: str = ""


class IngestEventItem(BaseModel):
    event_id: Optional[str] = None
    device_id: str = "external-device"
    source: str = "external_ingest"
    event_type: str = "app_usage"
    app_name: str = ""
    bundle_id: str = ""
    detail: str = ""
    category: str = "neutral"
    location_label: str = ""
    started_at: str
    ended_at: Optional[str] = None
    duration_sec: int = 0
    payload: Optional[Dict[str, Any]] = None


class IngestBatchReq(BaseModel):
    device: Optional[Dict[str, Any]] = None
    events: List[IngestEventItem]


class AgentAlertReq(BaseModel):
    title: str
    message: str
    level: str = "normal"
    source: str = "agent"
    app_name: str = "Person Evoke"


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/api/health")
async def health() -> Dict[str, Any]:
    bridge_ok = False
    bridge_err = None
    try:
        async with BridgeClient() as client:
            pong = await client.ping()
            bridge_ok = bool(pong.get("ok"))
    except Exception as exc:
        bridge_err = str(exc)

    conn = _db()
    try:
        routine_count = conn.execute("SELECT COUNT(*) FROM routines").fetchone()[0]
        calendar_count = conn.execute("SELECT COUNT(*) FROM calendar_events WHERE enabled = 1").fetchone()[0]
        task_pending = conn.execute(
            "SELECT COUNT(*) FROM study_tasks WHERE status IN ('pending', 'active', 'overdue')"
        ).fetchone()[0]
        active_focus = conn.execute(
            "SELECT id, title, ends_at FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()

    return {
        "ok": True,
        "db_ok": True,
        "bridge_ok": bridge_ok,
        "bridge_error": bridge_err,
        "band_connected": band_manager.connected,
        "band_last_connected_at": band_manager.last_connected_at,
        "band_last_error": band_manager.last_error,
        "band_uuid": os.environ.get("BAND_UUID", ""),
        "auth_configured": bool(os.environ.get("BAND_AUTH_KEY", "")),
        "local_time": _now_str(),
        "routine_count": routine_count,
        "calendar_count": calendar_count,
        "study_pending_count": task_pending,
        "active_focus": dict(active_focus) if active_focus else None,
    }


@app.post("/api/band/connect")
async def band_connect() -> Dict[str, Any]:
    try:
        res = await band_manager.reconnect()
        log_action("web", "band_connect", "ok", "persistent session ready")
        return res
    except Exception as exc:
        log_action("web", "band_connect", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/disconnect")
async def band_disconnect() -> Dict[str, Any]:
    res = await band_manager.disconnect()
    log_action("web", "band_disconnect", "ok", "released by user")
    return res


@app.get("/api/band/scan")
async def band_scan(timeout: float = 8.0) -> Dict[str, Any]:
    try:
        async with BridgeClient() as client:
            devices = await client.scan(timeout=timeout)
        return {"ok": True, "devices": devices}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/status")
async def band_status() -> Dict[str, Any]:
    try:
        async def _do(band: MiBandV2Session) -> tuple[Dict[str, Any], Dict[str, Any]]:
            return await band.get_battery(), await band.get_device_info()

        bat, info = await band_manager.run(_do)
        log_action("web", "band_status", "ok", f"battery={bat.get('level_percent')}%")
        return {"ok": True, "battery": bat, "info": info}
    except Exception as exc:
        log_action("web", "band_status", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/stats")
async def band_stats(wait: float = 18.0) -> Dict[str, Any]:
    try:
        async def _do(band: MiBandV2Session) -> tuple[Dict[str, Any], Dict[str, Any]]:
            return await band.get_battery(), await band.get_realtime_stats(wait_sec=wait)

        bat, stats = await band_manager.run(_do)
        conn = _db()
        try:
            _save_health_snapshot(conn, bat, stats)
        finally:
            conn.close()
        log_action("web", "band_stats", "ok", json.dumps(stats, ensure_ascii=False))
        return {"ok": True, "stats": stats, "battery": bat}
    except Exception as exc:
        log_action("web", "band_stats", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/health/sync")
async def band_health_sync(include_past: bool = True, max_files: int = 24) -> Dict[str, Any]:
    try:
        sync_res = await band_manager.run(
            lambda band: band.sync_health_files(
                include_past=include_past,
                max_files=max(1, min(int(max_files), 60)),
                keep_on_device=True,
            )
        )
        conn = _db()
        try:
            saved = _save_synced_health_data(conn, sync_res)
            ov = _get_health_overview(conn, days=7, limit=200)
        finally:
            conn.close()
        _broadcast_event("health_synced", {"saved": saved, "overview": ov})
        log_action(
            "web",
            "health_sync",
            "ok",
            f"files={sync_res.get('files_fetched')}/{sync_res.get('files_discovered')} "
            f"daily={len(sync_res.get('daily_samples') or [])} "
            f"manual={len(sync_res.get('manual_samples') or [])} "
            f"sleep={len(sync_res.get('sleep_sessions') or [])}",
        )
        return {
            "ok": True,
            "sync": {
                "files_discovered": sync_res.get("files_discovered"),
                "files_selected": sync_res.get("files_selected"),
                "files_fetched": sync_res.get("files_fetched"),
                "daily_count": len(sync_res.get("daily_samples") or []),
                "manual_count": len(sync_res.get("manual_samples") or []),
                "sleep_count": len(sync_res.get("sleep_sessions") or []),
                "parse_errors": sync_res.get("parse_errors") or [],
                "latest": sync_res.get("latest"),
            },
            "saved": saved,
            "overview": ov,
        }
    except Exception as exc:
        log_action("web", "health_sync", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/health/metrics")
async def get_health_metrics(days: int = 7, limit: int = 200) -> Dict[str, Any]:
    conn = _db()
    try:
        ov = _get_health_overview(conn, days=days, limit=limit)
        return {"ok": True, **ov}
    finally:
        conn.close()


@app.get("/api/band/health/config")
async def get_band_health_config() -> Dict[str, Any]:
    try:
        cfg = await band_manager.run(lambda band: band.get_health_config())
        return {"ok": True, "config": cfg}
    except Exception as exc:
        log_action("web", "get_health_config", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.put("/api/band/health/config")
async def set_band_health_config(req: HealthConfigReq) -> Dict[str, Any]:
    try:
        async def _apply(band: MiBandV2Session) -> Dict[str, Any]:
            if (
                req.spo2_mode is not None
                or req.spo2_alarm_low_enabled is not None
                or req.spo2_alarm_low_threshold is not None
            ):
                cur_sp = await band.get_spo2_config()
                await band.set_spo2_config(
                    mode=cur_sp["mode"] if req.spo2_mode is None else req.spo2_mode,
                    alarm_low_enabled=req.spo2_alarm_low_enabled,
                    alarm_low_threshold=req.spo2_alarm_low_threshold,
                )
            if req.stress_all_day is not None or req.stress_relax_reminder is not None:
                cur_st = await band.get_stress_config()
                await band.set_stress_config(
                    all_day_tracking=cur_st["all_day_tracking"] if req.stress_all_day is None else req.stress_all_day,
                    relax_reminder_enabled=req.stress_relax_reminder,
                )
            if any(
                v is not None
                for v in (
                    req.hr_enabled,
                    req.hr_interval,
                    req.hr_advanced_sleep,
                    req.hr_alarm_high_enabled,
                    req.hr_alarm_high_threshold,
                    req.hr_alarm_low_enabled,
                    req.hr_alarm_low_threshold,
                )
            ):
                await band.set_heart_rate_config(
                    enabled=req.hr_enabled,
                    interval=req.hr_interval,
                    advanced_sleep_monitoring=req.hr_advanced_sleep,
                    alarm_high_enabled=req.hr_alarm_high_enabled,
                    alarm_high_threshold=req.hr_alarm_high_threshold,
                    alarm_low_enabled=req.hr_alarm_low_enabled,
                    alarm_low_threshold=req.hr_alarm_low_threshold,
                )
            return await band.get_health_config()

        cfg = await band_manager.run(_apply)
        log_action("web", "set_health_config", "ok", json.dumps(cfg, ensure_ascii=False))
        return {"ok": True, "config": cfg}
    except Exception as exc:
        log_action("web", "set_health_config", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/events")
async def sse_events():
    q: asyncio.Queue[str] = asyncio.Queue(maxsize=64)
    _sse_clients.add(q)

    async def _gen():
        try:
            init_payload = {
                "band_connected": band_manager.connected,
                "current_mac_app": _current_mac_app,
                "recent_band_events": list(_recent_band_events)[:10],
            }
            yield f"event: connected\ndata: {json.dumps(init_payload, ensure_ascii=False)}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=20.0)
                    yield msg
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            _sse_clients.discard(q)

    return StreamingResponse(_gen(), media_type="text/event-stream")


@app.get("/api/band/cached-state")
async def band_cached_state() -> Dict[str, Any]:
    return {"ok": True, "cached": _cached_sync_state is not None, "state": _cached_sync_state}


@app.get("/api/band/events")
async def list_band_events() -> Dict[str, Any]:
    return {"ok": True, "events": list(_recent_band_events)}


@app.get("/api/band/sync-all")
async def band_sync_all(wait: float = 18.0) -> Dict[str, Any]:
    global _cached_sync_state
    try:
        state = await band_manager.run(lambda band: band.sync_all_state(stats_wait_sec=wait))
        conn = _db()
        try:
            snap = _save_health_snapshot(conn, state.get("battery"), state.get("stats"))
        finally:
            conn.close()
        result = {"ok": True, **state, "snapshot": snap}
        _cached_sync_state = result
        log_action(
            "web",
            "sync_all",
            "ok",
            f"{state.get('elapsed_ms')}ms bat={(state.get('battery') or {}).get('level_percent')}% alarms={len((state.get('alarms') or {}).get('alarms', []))} reminders={len((state.get('reminders') or {}).get('reminders', []))}",
        )
        asyncio.create_task(_sync_rpk_state_bg())
        return result
    except Exception as exc:
        log_action("web", "sync_all", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/dnd")
async def get_band_dnd() -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.get_dnd())
        return {"ok": True, **res}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.put("/api/band/dnd")
async def set_band_dnd(req: DndReq) -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.set_dnd(req.enabled))
        log_action("web", "dnd", "ok", f"enabled={req.enabled}")
        return res
    except Exception as exc:
        log_action("web", "dnd", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/music-hud")
async def push_band_music_hud(req: MusicHudReq) -> Dict[str, Any]:
    try:
        res = await band_manager.run(
            lambda band: band.set_music_info(state=req.state, track=req.track, artist=req.artist, volume=req.volume)
        )
        if req.notify_screen:
            await _alert_band(
                title=f"🎵 {req.track}",
                message=req.artist or "音乐屏状态已更新（打开手环「音乐」应用即可控键）",
                level="gentle",
                source="web",
            )
        log_action("web", "music_hud", "ok", f"{req.track} | {req.artist} ack={res.get('ack_received')}")
        return res
    except Exception as exc:
        log_action("web", "music_hud", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/weather")
async def get_band_weather() -> Dict[str, Any]:
    conn = _db()
    try:
        cfg = _get_monitor_config(conn)
    finally:
        conn.close()
    return {
        "ok": True,
        "cached": _cached_weather is not None,
        "weather": _cached_weather,
        "city": cfg.get("weather_city", "Beijing"),
        "auto_sync": bool(cfg.get("weather_auto_sync", True)),
    }


@app.post("/api/band/weather/sync")
async def sync_band_weather(req: Optional[WeatherSyncReq] = None) -> Dict[str, Any]:
    try:
        r = req or WeatherSyncReq()
        return await _sync_weather_to_band(city=r.city, lat=r.lat, lon=r.lon, source="web")
    except Exception as exc:
        log_action("web", "sync_weather", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/weather/auto-locate")
async def auto_locate_weather() -> Dict[str, Any]:
    try:
        geo = await asyncio.to_thread(_http_get_json, "http://ip-api.com/json/?lang=zh-CN", 5.0, 2)
        if geo.get("status") != "success":
            raise RuntimeError(geo.get("message") or "IP 定位返回失败")
        city = str(geo.get("city") or geo.get("regionName") or "Beijing").strip()
        lat = float(geo["lat"])
        lon = float(geo["lon"])
        conn = _db()
        try:
            _save_monitor_config(conn, {"weather_city": city, "weather_lat": lat, "weather_lon": lon})
        finally:
            conn.close()
        res = await _sync_weather_to_band(city=city, lat=lat, lon=lon, source="auto_locate")
        return {"ok": True, "location": {"city": city, "country": geo.get("country"), "lat": lat, "lon": lon}, **res}
    except Exception as exc:
        log_action("web", "auto_locate_weather", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/rpks")
async def list_band_rpks() -> Dict[str, Any]:
    local_meta = None
    if RPK_DEFAULT_PATH.exists():
        with contextlib.suppress(Exception):
            raw = RPK_DEFAULT_PATH.read_bytes()
            m = parse_rpk_metadata(raw)
            m.pop("md5", None)
            local_meta = {"path": str(RPK_DEFAULT_PATH), **m}
    band_apps: List[Dict[str, Any]] = []
    band_err: Optional[str] = None
    try:
        res = await band_manager.run(lambda band: band.get_rpks())
        band_apps = res.get("apps", [])
    except Exception as exc:
        band_err = str(exc)
    return {"ok": True, "apps": band_apps, "band_error": band_err, "local_rpk": local_meta}


@app.post("/api/band/rpk/install")
async def install_band_rpk(req: Optional[RpkInstallReq] = None) -> Dict[str, Any]:
    if req and req.base64_rpk:
        try:
            rpk_bytes = base64.b64decode(req.base64_rpk)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Base64 解码失败: {exc}") from exc
    else:
        if not RPK_DEFAULT_PATH.exists():
            raise HTTPException(status_code=404, detail=f"未找到本地编译的 RPK 文件: {RPK_DEFAULT_PATH}")
        rpk_bytes = RPK_DEFAULT_PATH.read_bytes()

    def _on_prog(part: int, total: int, pct: int) -> None:
        if part == 1 or part == total or part % 3 == 0:
            _broadcast_event("rpk_progress", {"part": part, "total": total, "percent": pct})

    try:
        res = await band_manager.run(lambda band: band.install_rpk(rpk_bytes, progress_cb=_on_prog))
        log_action("web", "rpk_install", "ok", f"{res['meta']['id']} ({res['total_parts']} parts)")
        return res
    except Exception as exc:
        log_action("web", "rpk_install", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.delete("/api/band/rpk/{app_id}")
async def delete_band_rpk(app_id: str) -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.delete_rpk(app_id))
        log_action("web", "rpk_delete", "ok", app_id)
        return res
    except Exception as exc:
        log_action("web", "rpk_delete", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/rpk/send")
async def send_band_rpk_msg(req: Optional[RpkSendReq] = None) -> Dict[str, Any]:
    r = req or RpkSendReq()
    if r.payload is not None:
        payload_obj = r.payload
    elif r.sync_state:
        conn = _db()
        try:
            payload_obj = _build_rpk_state_payload(conn)
        finally:
            conn.close()
    else:
        raise HTTPException(status_code=400, detail="需要提供 payload 或开启 sync_state")

    raw = json.dumps(payload_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        res = await band_manager.run(
            lambda band: band.send_rpk_message(r.app_id, raw, launch=r.launch, sync_connected=r.sync_connected)
        )
        log_action("web", "rpk_send", "ok", f"{r.app_id} {len(raw)}B")
        return {**res, "payload": payload_obj}
    except Exception as exc:
        log_action("web", "rpk_send", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/screen-on")
async def get_band_screen_on() -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.get_screen_on_notifications())
        return {"ok": True, **res}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/probe-settings")
async def probe_band_settings() -> Dict[str, Any]:
    try:
        return await band_manager.run(lambda band: band.probe_readable_settings())
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.put("/api/band/screen-on")
async def set_band_screen_on(req: ScreenOnReq) -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.set_screen_on_notifications(req.enabled))
        log_action("web", "screen_on_notif", "ok", f"enabled={req.enabled}")
        return res
    except Exception as exc:
        log_action("web", "screen_on_notif", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/notif-settings")
async def get_band_notif_settings() -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.get_misc_notification_settings())
        return {"ok": True, **res}
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.put("/api/band/notif-settings")
async def set_band_notif_settings(req: NotifSettingsReq) -> Dict[str, Any]:
    try:
        res = await band_manager.run(
            lambda band: band.set_misc_notification_settings(
                wake_screen=req.wake_screen,
                only_when_worn=req.only_when_worn,
                only_when_phone_locked=req.only_when_phone_locked,
            )
        )
        log_action(
            "web",
            "notif_settings",
            "ok",
            f"wake={req.wake_screen} only_when_worn={req.only_when_worn} only_locked={req.only_when_phone_locked}",
        )
        return res
    except Exception as exc:
        log_action("web", "notif_settings", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/vibrate")
async def band_vibrate(req: VibrateReq) -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.vibrate_pulse(req.duration_sec))
        log_action("web", "vibrate", "ok", f"{req.duration_sec}s")
        return res
    except Exception as exc:
        log_action("web", "vibrate", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/notify")
async def band_notify(req: NotifyReq) -> Dict[str, Any]:
    try:
        res = await band_manager.run(
            lambda band: band.send_alert(req.title, req.message, level=req.level, app_name=req.app_name)
        )
        log_action(
            "web",
            "notify",
            "ok",
            f"[{req.level}] ack={res.get('ack_received')} {req.title}: {req.message}",
        )
        return res
    except Exception as exc:
        log_action("web", "notify", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/alarms")
async def get_band_alarms() -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.get_alarms())
        log_action("web", "get_alarms", "ok", f"count={len(res.get('alarms', []))}")
        return {"ok": True, **res}
    except Exception as exc:
        log_action("web", "get_alarms", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/alarms")
async def add_band_alarm(req: AlarmReq) -> Dict[str, Any]:
    try:
        h, m, _ = _parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = _normalize_mode(req.mode)
    if mode == "weekend":
        mode = "custom"
        week_days = 96
    else:
        week_days = req.week_days
    try:
        res = await band_manager.run(
            lambda band: band.add_alarm(h, m, req.label, mode, week_days, req.enabled)
        )
        log_action("web", "add_alarm", "ok", f"{h:02d}:{m:02d} {req.label}")
        return res
    except Exception as exc:
        log_action("web", "add_alarm", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.put("/api/band/alarms/{alarm_id}")
async def update_band_alarm(alarm_id: int, req: AlarmReq) -> Dict[str, Any]:
    try:
        h, m, _ = _parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = _normalize_mode(req.mode)
    week_days = 96 if mode == "weekend" else req.week_days
    if mode == "weekend":
        mode = "custom"
    try:
        res = await band_manager.run(
            lambda band: band.update_alarm(alarm_id, h, m, req.label, mode, week_days, req.enabled)
        )
        log_action("web", "update_alarm", "ok", f"id={alarm_id} enabled={req.enabled}")
        return res
    except Exception as exc:
        log_action("web", "update_alarm", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.delete("/api/band/alarms/{alarm_id}")
async def delete_band_alarm(alarm_id: int) -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.remove_alarm(alarm_id))
        log_action("web", "delete_alarm", "ok", f"id={alarm_id}")
        return res
    except Exception as exc:
        log_action("web", "delete_alarm", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/band/reminders")
async def get_band_reminders() -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.get_reminders())
        log_action("web", "get_reminders", "ok", f"count={len(res.get('reminders', []))}")
        return {"ok": True, **res}
    except Exception as exc:
        log_action("web", "get_reminders", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/band/reminders")
async def add_band_reminder(req: ReminderReq) -> Dict[str, Any]:
    try:
        date_str = _parse_date_str(req.date)
        _, _, time_str = _parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = _normalize_mode(req.mode, default="once")
    try:
        res = await band_manager.run(
            lambda band: band.add_reminder(date_str, time_str, req.title.strip() or "日程提醒", mode, req.repeat_flags)
        )
        log_action("web", "add_reminder", "ok", f"{date_str} {time_str} {req.title}")
        return res
    except Exception as exc:
        log_action("web", "add_reminder", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.put("/api/band/reminders/{reminder_id}")
async def update_band_reminder(reminder_id: int, req: ReminderReq) -> Dict[str, Any]:
    try:
        date_str = _parse_date_str(req.date)
        _, _, time_str = _parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = _normalize_mode(req.mode, default="once")
    try:
        res = await band_manager.run(
            lambda band: band.update_reminder(
                reminder_id, date_str, time_str, req.title.strip() or "日程提醒", mode, req.repeat_flags
            )
        )
        log_action("web", "update_reminder", "ok", f"id={reminder_id} {date_str} {time_str}")
        return res
    except Exception as exc:
        log_action("web", "update_reminder", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.delete("/api/band/reminders/{reminder_id}")
async def delete_band_reminder(reminder_id: int) -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.remove_reminder(reminder_id))
        log_action("web", "delete_reminder", "ok", f"id={reminder_id}")
        return res
    except Exception as exc:
        log_action("web", "delete_reminder", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/parse-batch")
async def api_parse_batch(req: BatchTextReq) -> Dict[str, Any]:
    try:
        items = parse_batch_text(req.content)
        return {"ok": True, "count": len(items), "items": items}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/band/alarms/import")
async def import_band_alarms(req: BatchTextReq) -> Dict[str, Any]:
    try:
        items = parse_batch_text(req.content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not items:
        raise HTTPException(status_code=400, detail="没有可导入的闹钟条目")

    async def _do(band: MiBandV2Session) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        if req.replace_existing:
            existing = await band.get_alarms()
            for al in existing.get("alarms", []):
                await band.remove_alarm(al["id"])
                await asyncio.sleep(0.12)
        for it in items:
            mode = it["mode"]
            week_days = 0
            if mode == "weekend":
                mode = "custom"
                week_days = 96
            try:
                r = await band.add_alarm(
                    it["hour"], it["minute"], it["label"], mode, week_days, it["enabled"]
                )
                results.append({"time": it["time"], "label": it["label"], "ok": True, "res": r})
            except Exception as exc:
                results.append({"time": it["time"], "label": it["label"], "ok": False, "error": str(exc)})
            await asyncio.sleep(0.15)
        return results

    try:
        results = await band_manager.run(_do)
        ok_count = sum(1 for r in results if r["ok"])
        log_action("web", "import_alarms", "ok", f"{ok_count}/{len(results)} imported")
        return {"ok": True, "imported": ok_count, "total": len(results), "results": results}
    except Exception as exc:
        log_action("web", "import_alarms", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/calendar")
async def list_calendar_events() -> Dict[str, Any]:
    conn = _db()
    try:
        rows = conn.execute("SELECT * FROM calendar_events ORDER BY start_time ASC, id ASC").fetchall()
        return {"ok": True, "events": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/calendar")
async def create_calendar_event(req: CalendarEventReq) -> Dict[str, Any]:
    try:
        start_s = _normalize_dt_str(req.start_time)
        end_s = _normalize_dt_str(req.end_time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    conn = _db()
    try:
        cur = conn.execute(
            """
            INSERT INTO calendar_events (
                title, description, location, start_time, end_time, all_day, notify_minutes_before, enabled, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                req.title.strip() or "日程",
                req.description.strip(),
                req.location.strip(),
                start_s,
                end_s,
                int(req.all_day),
                max(0, int(req.notify_minutes_before)),
                int(req.enabled),
                _now_str(),
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {"ok": True, "event": dict(row)}
    finally:
        conn.close()


@app.put("/api/calendar/{event_id}")
async def update_calendar_event(event_id: int, req: CalendarEventReq) -> Dict[str, Any]:
    try:
        start_s = _normalize_dt_str(req.start_time)
        end_s = _normalize_dt_str(req.end_time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    conn = _db()
    try:
        conn.execute(
            """
            UPDATE calendar_events
            SET title = ?, description = ?, location = ?, start_time = ?, end_time = ?,
                all_day = ?, notify_minutes_before = ?, enabled = ?
            WHERE id = ?
            """,
            (
                req.title.strip() or "日程",
                req.description.strip(),
                req.location.strip(),
                start_s,
                end_s,
                int(req.all_day),
                max(0, int(req.notify_minutes_before)),
                int(req.enabled),
                event_id,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="日历事件不存在")
        return {"ok": True, "event": dict(row)}
    finally:
        conn.close()


@app.delete("/api/calendar/{event_id}")
async def delete_calendar_event(event_id: int) -> Dict[str, Any]:
    conn = _db()
    try:
        conn.execute("DELETE FROM calendar_events WHERE id = ?", (event_id,))
        conn.commit()
        return {"ok": True, "deleted_id": event_id}
    finally:
        conn.close()


@app.post("/api/band/calendar/sync")
async def sync_band_calendar() -> Dict[str, Any]:
    uuid, key = _band_creds()
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT * FROM calendar_events WHERE enabled = 1 ORDER BY start_time ASC, id ASC LIMIT 50"
        ).fetchall()
    finally:
        conn.close()

    payload: List[Dict[str, Any]] = []
    for r in rows:
        start_ts = int(_parse_dt(r["start_time"]).timestamp())
        end_ts = int(_parse_dt(r["end_time"]).timestamp())
        if end_ts < start_ts:
            end_ts = start_ts + 1800
        payload.append(
            {
                "title": r["title"],
                "description": r["description"],
                "location": r["location"],
                "start": start_ts,
                "end": end_ts,
                "all_day": bool(r["all_day"]),
                "notify_minutes_before": int(r["notify_minutes_before"]),
            }
        )

    try:
        res = await band_manager.run(lambda band: band.sync_calendar(payload, disabled=False))
        log_action("web", "sync_calendar", "ok", f"count={res.get('synced_count')} ack={res.get('ack_received')}")
        return res
    except Exception as exc:
        log_action("web", "sync_calendar", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


def _parse_ics_dt(raw_val: str) -> tuple[str, bool]:
    val = raw_val.strip()
    if re.fullmatch(r"\d{8}", val):
        dt = datetime.datetime.strptime(val, "%Y%m%d")
        return dt.strftime("%Y-%m-%d 00:00"), True
    m = re.fullmatch(r"(\d{8}T\d{6})(Z?)", val)
    if m:
        dt = datetime.datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
        if m.group(2) == "Z":
            dt_utc = dt.replace(tzinfo=datetime.timezone.utc)
            dt = dt_utc.astimezone().replace(tzinfo=None)
        return dt.strftime("%Y-%m-%d %H:%M"), False
    return _normalize_dt_str(val), False


def _unescape_ics_text(val: str) -> str:
    return (
        val.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def parse_ics_events(content: str) -> List[Dict[str, Any]]:
    unfolded = re.sub(r"\r?\n[ \t]", "", content)
    blocks = re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", unfolded, flags=re.S | re.I)
    events: List[Dict[str, Any]] = []
    for blk in blocks:
        props: Dict[str, str] = {}
        for line in blk.splitlines():
            line = line.strip()
            if not line or ":" not in line:
                continue
            key_part, val_part = line.split(":", 1)
            prop_name = key_part.split(";", 1)[0].strip().upper()
            if prop_name not in props:
                props[prop_name] = val_part.strip()
        if "SUMMARY" not in props or "DTSTART" not in props:
            continue
        start_s, all_day = _parse_ics_dt(props["DTSTART"])
        if "DTEND" in props:
            end_s, _ = _parse_ics_dt(props["DTEND"])
        else:
            dt_start = _parse_dt(start_s)
            end_s = (dt_start + datetime.timedelta(hours=24 if all_day else 1)).strftime("%Y-%m-%d %H:%M")
        events.append(
            {
                "title": _unescape_ics_text(props["SUMMARY"]) or "日历日程",
                "description": _unescape_ics_text(props.get("DESCRIPTION", "")),
                "location": _unescape_ics_text(props.get("LOCATION", "")),
                "start_time": start_s,
                "end_time": end_s,
                "all_day": all_day,
                "notify_minutes_before": 10,
            }
        )
    return events


@app.post("/api/calendar/import-ics")
async def import_ics_calendar(req: IcsImportReq) -> Dict[str, Any]:
    try:
        events = parse_ics_events(req.content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f".ics 解析失败: {exc}") from exc
    if not events:
        raise HTTPException(status_code=400, detail="未在 .ics 中找到有效 VEVENT 日程")
    conn = _db()
    now = _now_str()
    try:
        for ev in events[:50]:
            conn.execute(
                """
                INSERT INTO calendar_events (
                    title, description, location, start_time, end_time, all_day, notify_minutes_before, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    ev["title"],
                    ev["description"],
                    ev["location"],
                    ev["start_time"],
                    ev["end_time"],
                    int(ev["all_day"]),
                    int(ev["notify_minutes_before"]),
                    now,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    sync_res = None
    if req.sync_to_band:
        sync_res = await sync_band_calendar()
    log_action("web", "import_ics", "ok", f"imported={len(events[:50])} synced={bool(sync_res)}")
    return {"ok": True, "imported": len(events[:50]), "sync_result": sync_res}


@app.get("/api/band/sedentary")
async def get_sedentary() -> Dict[str, Any]:
    try:
        res = await band_manager.run(lambda band: band.get_sedentary())
        log_action("web", "get_sedentary", "ok", json.dumps(res, ensure_ascii=False))
        return {"ok": True, "sedentary": res}
    except Exception as exc:
        log_action("web", "get_sedentary", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.put("/api/band/sedentary")
async def set_sedentary(req: SedentaryReq) -> Dict[str, Any]:
    try:
        sh, sm, _ = _parse_hhmm(req.start_time)
        eh, em, _ = _parse_hhmm(req.end_time)
        lsh, lsm, _ = _parse_hhmm(req.lunch_start)
        leh, lem, _ = _parse_hhmm(req.lunch_end)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        res = await band_manager.run(
            lambda band: band.set_sedentary(
                on=req.on,
                start_hour=sh,
                start_minute=sm,
                end_hour=eh,
                end_minute=em,
                no_disturb_lunch=req.no_disturb_lunch,
                lunch_start_hour=lsh,
                lunch_start_minute=lsm,
                lunch_end_hour=leh,
                lunch_end_minute=lem,
                stretch_guide=req.stretch_guide,
            )
        )
        log_action("web", "set_sedentary", "ok", json.dumps(res, ensure_ascii=False))
        return res
    except Exception as exc:
        log_action("web", "set_sedentary", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/routines")
async def list_routines() -> Dict[str, Any]:
    conn = _db()
    try:
        rows = conn.execute("SELECT * FROM routines ORDER BY time ASC, id ASC").fetchall()
        return {"ok": True, "routines": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/routines")
async def create_routine(req: RoutineReq) -> Dict[str, Any]:
    try:
        _, _, hhmm = _parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = _normalize_mode(req.mode)
    msg = req.message.strip() or req.title.strip()
    conn = _db()
    try:
        cur = conn.execute(
            "INSERT INTO routines (time, title, message, mode, vibrate, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (hhmm, req.title.strip(), msg, mode, int(req.vibrate), int(req.enabled), _now_str()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM routines WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {"ok": True, "routine": dict(row)}
    finally:
        conn.close()


@app.put("/api/routines/{routine_id}")
async def update_routine(routine_id: int, req: RoutineReq) -> Dict[str, Any]:
    try:
        _, _, hhmm = _parse_hhmm(req.time)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    mode = _normalize_mode(req.mode)
    msg = req.message.strip() or req.title.strip()
    conn = _db()
    try:
        conn.execute(
            "UPDATE routines SET time = ?, title = ?, message = ?, mode = ?, vibrate = ?, enabled = ? WHERE id = ?",
            (hhmm, req.title.strip(), msg, mode, int(req.vibrate), int(req.enabled), routine_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="日程不存在")
        return {"ok": True, "routine": dict(row)}
    finally:
        conn.close()


@app.delete("/api/routines/{routine_id}")
async def delete_routine(routine_id: int) -> Dict[str, Any]:
    conn = _db()
    try:
        conn.execute("DELETE FROM routines WHERE id = ?", (routine_id,))
        conn.commit()
        return {"ok": True, "deleted_id": routine_id}
    finally:
        conn.close()


@app.post("/api/routines/import")
async def import_routines(req: BatchTextReq) -> Dict[str, Any]:
    try:
        items = parse_batch_text(req.content)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not items:
        raise HTTPException(status_code=400, detail="没有可导入的日程")
    now = _now_str()
    conn = _db()
    try:
        if req.replace_existing:
            conn.execute("DELETE FROM routines")
        for it in items:
            conn.execute(
                "INSERT INTO routines (time, title, message, mode, vibrate, enabled, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (it["time"], it["label"], it["message"], it["mode"], int(it["vibrate"]), int(it["enabled"]), now),
            )
        conn.commit()
        rows = conn.execute("SELECT * FROM routines ORDER BY time ASC, id ASC").fetchall()
        log_action("web", "import_routines", "ok", f"imported {len(items)} routines")
        return {"ok": True, "imported": len(items), "routines": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/routines/{routine_id}/test")
async def test_routine(routine_id: int) -> Dict[str, Any]:
    conn = _db()
    try:
        row = conn.execute("SELECT * FROM routines WHERE id = ?", (routine_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="日程不存在")
    try:
        res = await _fire_routine(row, source="manual_test")
        return {"ok": True, "result": res}
    except Exception as exc:
        log_action("manual_test", f"routine:{row['time']} {row['title']}", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/monitor/config")
async def get_monitor_config() -> Dict[str, Any]:
    conn = _db()
    try:
        return {"ok": True, "config": _get_monitor_config(conn)}
    finally:
        conn.close()


@app.put("/api/monitor/config")
async def update_monitor_config(req: MonitorConfigReq) -> Dict[str, Any]:
    updates = req.model_dump(exclude_none=True)
    for field in ("active_hours_start", "active_hours_end"):
        if field in updates:
            try:
                _, _, updates[field] = _parse_hhmm(str(updates[field]))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    conn = _db()
    try:
        cfg = _save_monitor_config(conn, updates)
        log_action("web", "monitor_config", "ok", json.dumps(cfg, ensure_ascii=False))
        return {"ok": True, "config": cfg}
    finally:
        conn.close()


@app.get("/api/monitor/snapshots")
async def list_monitor_snapshots(limit: int = 48) -> Dict[str, Any]:
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT * FROM health_snapshots ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)
        ).fetchall()
        return {"ok": True, "snapshots": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/monitor/collect")
async def collect_monitor_snapshot() -> Dict[str, Any]:
    try:
        async def _do(band: MiBandV2Session) -> tuple[Dict[str, Any], Dict[str, Any]]:
            return await band.get_battery(), await band.get_realtime_stats(wait_sec=18.0)

        bat, stats = await band_manager.run(_do)
    except Exception as exc:
        log_action("web", "monitor_collect", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    conn = _db()
    try:
        cfg = _get_monitor_config(conn)
        snap = _save_health_snapshot(conn, bat, stats)
        anomalies = _evaluate_snapshot_anomalies(conn, snap, cfg) if snap else []
    finally:
        conn.close()

    for an in anomalies:
        await _alert_band(an["title"], an["message"], level=an["level"], source="agent_supervisor")
    log_action("web", "monitor_collect", "ok", f"bat={bat.get('level_percent')}% alerts={len(anomalies)}")
    return {"ok": True, "snapshot": snap, "battery": bat, "stats": stats, "alerts_triggered": anomalies}


@app.get("/api/study/tasks")
async def list_study_tasks() -> Dict[str, Any]:
    conn = _db()
    try:
        rows = conn.execute(
            "SELECT * FROM study_tasks ORDER BY CASE status WHEN 'overdue' THEN 0 WHEN 'active' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END, id DESC"
        ).fetchall()
        return {"ok": True, "tasks": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/study/tasks")
async def create_study_task(req: StudyTaskReq) -> Dict[str, Any]:
    try:
        sched_s = _normalize_dt_str(req.scheduled_time, allow_empty=True)
        dl_s = _normalize_dt_str(req.deadline, allow_empty=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    conn = _db()
    try:
        cur = conn.execute(
            """
            INSERT INTO study_tasks (
                title, subject, planned_minutes, scheduled_time, deadline, strictness, status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                req.title.strip() or "学习任务",
                req.subject.strip() or "通用学习",
                max(5, int(req.planned_minutes)),
                sched_s,
                dl_s,
                req.strictness if req.strictness in ("gentle", "normal", "strict") else "normal",
                req.status if req.status in ("pending", "active", "completed", "overdue") else "pending",
                _now_str(),
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
        return {"ok": True, "task": dict(row)}
    finally:
        conn.close()


@app.put("/api/study/tasks/{task_id}")
async def update_study_task(task_id: int, req: StudyTaskReq) -> Dict[str, Any]:
    try:
        sched_s = _normalize_dt_str(req.scheduled_time, allow_empty=True)
        dl_s = _normalize_dt_str(req.deadline, allow_empty=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    status = req.status if req.status in ("pending", "active", "completed", "overdue") else "pending"
    completed_at = _now_str() if status == "completed" else ""
    conn = _db()
    try:
        conn.execute(
            """
            UPDATE study_tasks
            SET title = ?, subject = ?, planned_minutes = ?, scheduled_time = ?, deadline = ?,
                strictness = ?, status = ?, completed_at = ?,
                overdue_alerted = CASE WHEN ? IN ('pending', 'active') THEN 0 ELSE overdue_alerted END
            WHERE id = ?
            """,
            (
                req.title.strip() or "学习任务",
                req.subject.strip() or "通用学习",
                max(5, int(req.planned_minutes)),
                sched_s,
                dl_s,
                req.strictness if req.strictness in ("gentle", "normal", "strict") else "normal",
                status,
                completed_at,
                status,
                task_id,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="学习任务不存在")
        return {"ok": True, "task": dict(row)}
    finally:
        conn.close()


@app.delete("/api/study/tasks/{task_id}")
async def delete_study_task(task_id: int) -> Dict[str, Any]:
    conn = _db()
    try:
        conn.execute("DELETE FROM study_tasks WHERE id = ?", (task_id,))
        conn.commit()
        return {"ok": True, "deleted_id": task_id}
    finally:
        conn.close()


@app.get("/api/study/focus")
async def get_study_focus() -> Dict[str, Any]:
    conn = _db()
    try:
        active = conn.execute(
            "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        history = conn.execute(
            "SELECT * FROM focus_sessions ORDER BY id DESC LIMIT 15"
        ).fetchall()
        return {
            "ok": True,
            "active": _format_focus_session(active),
            "history": [_format_focus_session(r) for r in history],
        }
    finally:
        conn.close()


async def _start_study_focus_impl(req: FocusStartReq, push_rpk: bool = True) -> Dict[str, Any]:
    now = _now_dt()
    planned = max(1, min(int(req.planned_minutes), 360))
    interval = max(0, min(int(req.checkin_interval_min), 120))
    grace = max(1, min(int(req.grace_minutes), 30))
    strictness = req.strictness if req.strictness in ("gentle", "normal", "strict") else "normal"
    started_s = now.strftime("%Y-%m-%d %H:%M:%S")
    ends_s = (now + datetime.timedelta(minutes=planned)).strftime("%Y-%m-%d %H:%M:%S")
    next_checkin_s = (
        (now + datetime.timedelta(minutes=interval)).strftime("%Y-%m-%d %H:%M:%S") if interval > 0 else ""
    )

    conn = _db()
    try:
        conn.execute("UPDATE focus_sessions SET status = 'aborted' WHERE status = 'active'")
        if req.task_id is not None:
            conn.execute(
                "UPDATE study_tasks SET status = 'active' WHERE id = ? AND status IN ('pending', 'overdue')",
                (req.task_id,),
            )
        cur = conn.execute(
            """
            INSERT INTO focus_sessions (
                task_id, title, planned_minutes, checkin_interval_min, grace_minutes,
                strictness, status, started_at, ends_at, next_checkin_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?, ?)
            """,
            (
                req.task_id,
                req.title.strip() or "深度专注学习",
                planned,
                interval,
                grace,
                strictness,
                started_s,
                ends_s,
                next_checkin_s,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (cur.lastrowid,)).fetchone()
    finally:
        conn.close()

    notify_err = None
    try:
        await _alert_band(
            "开始学习监督",
            f"「{req.title.strip() or '深度专注学习'}」开始，计划 {planned} 分钟"
            + (f"，每 {interval} 分钟打卡一次。" if interval > 0 else "。"),
            level="gentle",
            source="agent_supervisor",
        )
        await _push_focus_music_hud()
    except Exception as exc:
        notify_err = str(exc)
        log_action("agent_supervisor", "focus_start_notify", "error", notify_err)

    fmt = _format_focus_session(row)
    _broadcast_event("focus_update", {"session": fmt, "source": "web"})
    if push_rpk:
        asyncio.create_task(_sync_rpk_state_bg(alert_text=f"开始专注：{fmt['title']}"))
    return {"ok": True, "session": fmt, "notify_error": notify_err}


@app.post("/api/study/focus/start")
async def start_study_focus(req: FocusStartReq) -> Dict[str, Any]:
    return await _start_study_focus_impl(req, push_rpk=True)


@app.post("/api/study/focus/checkin")
async def checkin_study_focus() -> Dict[str, Any]:
    fmt = await _complete_active_checkin(source="web")
    if fmt is None:
        raise HTTPException(status_code=404, detail="当前没有进行中的专注监督会话")
    asyncio.create_task(_push_focus_music_hud())
    return {"ok": True, "session": fmt}


async def _stop_study_focus_impl(req: FocusStopReq, push_rpk: bool = True) -> Dict[str, Any]:
    final_status = req.status if req.status in ("completed", "aborted") else "completed"
    exited_deep_focus = False
    new_cfg: Optional[Dict[str, Any]] = None
    conn = _db()
    try:
        row = conn.execute(
            "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="当前没有进行中的专注监督会话")
        conn.execute(
            "UPDATE focus_sessions SET status = ?, checkin_pending_since = '' WHERE id = ?",
            (final_status, row["id"]),
        )
        if req.mark_task_completed and row["task_id"] is not None:
            conn.execute(
                "UPDATE study_tasks SET status = 'completed', completed_at = ? WHERE id = ?",
                (_now_str(), row["task_id"]),
            )
        cfg = _get_monitor_config(conn)
        if cfg.get("active_scene") == "deep_focus":
            new_cfg = _save_monitor_config(conn, {"active_scene": "daily", "distraction_grace_sec": 45})
            exited_deep_focus = True
        else:
            conn.commit()
        updated = conn.execute("SELECT * FROM focus_sessions WHERE id = ?", (row["id"],)).fetchone()
    finally:
        conn.close()

    if exited_deep_focus:
        if band_manager.connected:
            with contextlib.suppress(Exception):
                await band_manager.run(lambda band: band.set_dnd(False))
        _broadcast_event("scene_update", {"scene": "daily", "config": new_cfg, "dnd_enabled": False})
        log_action("web", "scene:daily", "ok", "退出深度冲刺自动切回日常办公，手环勿扰已关闭")

    log_action("web", "focus_stop", "ok", f"session={row['id']} status={final_status}")
    fmt = _format_focus_session(updated)
    _broadcast_event("focus_update", {"session": None, "source": "web"})
    asyncio.create_task(_push_focus_music_hud())
    if push_rpk:
        asyncio.create_task(_sync_rpk_state_bg(alert_text="专注已结束"))
    return {"ok": True, "session": fmt, "exited_deep_focus": exited_deep_focus}


@app.post("/api/study/focus/stop")
async def stop_study_focus(req: FocusStopReq) -> Dict[str, Any]:
    return await _stop_study_focus_impl(req, push_rpk=True)


@app.get("/api/activity/summary")
async def activity_summary() -> Dict[str, Any]:
    today_prefix = _now_dt().strftime("%Y-%m-%d")
    conn = _db()
    try:
        cfg = _get_monitor_config(conn)
        cat_rows = conn.execute(
            "SELECT category, SUM(duration_sec) AS secs FROM app_activity WHERE created_at LIKE ? GROUP BY category",
            (f"{today_prefix}%",),
        ).fetchall()
        top_rows = conn.execute(
            "SELECT app_name, category, SUM(duration_sec) AS secs FROM app_activity WHERE created_at LIKE ? GROUP BY app_name, category ORDER BY secs DESC LIMIT 8",
            (f"{today_prefix}%",),
        ).fetchall()
    finally:
        conn.close()
    cat_sec = {r["category"]: int(r["secs"] or 0) for r in cat_rows}
    focus_min = round(cat_sec.get("focus", 0) / 60, 1)
    distract_min = round(cat_sec.get("distraction", 0) / 60, 1)
    neutral_min = round(cat_sec.get("neutral", 0) / 60, 1)
    tracked = focus_min + distract_min
    ratio = round((focus_min / tracked) * 100) if tracked > 0 else 100

    live_win = dict(_current_mac_app)
    if cfg.get("mac_monitor_enabled", True) and not live_win.get("app_name"):
        with contextlib.suppress(Exception):
            async with BridgeClient() as client:
                win = await client.get_active_window()
            if win.get("ok"):
                an = str(win.get("app_name") or "")
                bid = str(win.get("bundle_id") or "")
                tt = str(win.get("tab_title") or "")
                tu = str(win.get("tab_url") or "")
                cat, label = _classify_mac_app(an, bid, cfg, tab_title=tt, tab_url=tu)
                live_win = {
                    "app_name": an,
                    "bundle_id": bid,
                    "tab_title": tt,
                    "tab_url": tu,
                    "display_label": label,
                    "category": cat,
                    "updated_at": _now_str(),
                }

    return {
        "ok": True,
        "current_app": live_win,
        "distraction_streak_sec": _distraction_streak_sec,
        "focus_minutes": focus_min,
        "distraction_minutes": distract_min,
        "neutral_minutes": neutral_min,
        "focus_ratio_percent": ratio,
        "top_apps": [
            {"app_name": r["app_name"], "category": r["category"], "minutes": round(int(r["secs"] or 0) / 60, 1)}
            for r in top_rows
        ],
    }


@app.get("/api/context/now")
async def get_context_now() -> Dict[str, Any]:
    conn = _db()
    try:
        return {"ok": True, **_build_current_context(conn)}
    finally:
        conn.close()


@app.get("/api/devices")
async def get_devices() -> Dict[str, Any]:
    conn = _db()
    try:
        if _current_host_context.get("updated_at"):
            net = _current_host_context.get("network") or {}
            rmac = _normalize_mac(str(net.get("router_mac") or ""))
            loc = _resolve_place_label(conn, rmac) if rmac else ""
            pwr = _current_host_context.get("power") or {}
            _upsert_device(
                conn,
                device_id="mac-local",
                name=str(_current_host_context.get("hostname") or "Mac"),
                device_type="desktop",
                platform="macos",
                status=str(_current_mac_app.get("status") or "active"),
                location_label=loc,
                router_mac=rmac,
                battery_percent=pwr.get("battery_percent"),
                last_seen_at=str(_current_host_context.get("updated_at") or _now_str()),
            )
            conn.commit()
        rows = conn.execute("SELECT * FROM devices ORDER BY last_seen_at DESC").fetchall()
        devices = []
        for r in rows:
            item = dict(r)
            try:
                item["meta"] = json.loads(item.pop("meta_json", "{}") or "{}")
            except Exception:
                item["meta"] = {}
            devices.append(item)
        return {"ok": True, "devices": devices}
    finally:
        conn.close()


@app.get("/api/timeline")
async def get_daily_timeline(date: Optional[str] = None, rebuild: bool = True) -> Dict[str, Any]:
    target_date = (date or "").strip() or _now_dt().strftime("%Y-%m-%d")
    conn = _db()
    try:
        if rebuild:
            data = _rebuild_daily_timeline(conn, target_date)
            return {"ok": True, **data}
        rows = conn.execute(
            "SELECT * FROM activity_segments WHERE date_str = ? ORDER BY started_at ASC",
            (target_date,),
        ).fetchall()
        if not rows:
            data = _rebuild_daily_timeline(conn, target_date)
            return {"ok": True, **data}
        segs = []
        summary_by_state: Dict[str, float] = {}
        summary_by_device: Dict[str, float] = {}
        summary_by_location: Dict[str, float] = {}
        for r in rows:
            d = dict(r)
            mins = round(int(d["duration_sec"] or 0) / 60, 1)
            try:
                d["meta"] = json.loads(d.pop("meta_json", "{}") or "{}")
            except Exception:
                d["meta"] = {}
            d["duration_min"] = mins
            segs.append(d)
            summary_by_state[d["state"]] = round(summary_by_state.get(d["state"], 0.0) + mins, 1)
            summary_by_device[d["primary_device"]] = round(summary_by_device.get(d["primary_device"], 0.0) + mins, 1)
            lk = d["location_label"] or "未标记地点"
            summary_by_location[lk] = round(summary_by_location.get(lk, 0.0) + mins, 1)
        return {
            "ok": True,
            "date": target_date,
            "segment_count": len(segs),
            "segments": segs,
            "summary_by_state": summary_by_state,
            "summary_by_device": summary_by_device,
            "summary_by_location": summary_by_location,
        }
    finally:
        conn.close()


@app.get("/api/context/stats")
async def get_context_stats(days: int = 7) -> Dict[str, Any]:
    days_clamped = max(1, min(days, 90))
    now_dt = _now_dt()
    start_dt = (now_dt - datetime.timedelta(days=days_clamped - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    start_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")
    conn = _db()
    try:
        # Ensure today's timeline is up to date
        _rebuild_daily_timeline(conn, now_dt.strftime("%Y-%m-%d"))
        state_rows = conn.execute(
            "SELECT state, SUM(duration_sec) AS secs FROM activity_segments WHERE started_at >= ? GROUP BY state",
            (start_str,),
        ).fetchall()
        dev_rows = conn.execute(
            "SELECT primary_device, SUM(duration_sec) AS secs FROM activity_segments WHERE started_at >= ? GROUP BY primary_device",
            (start_str,),
        ).fetchall()
        top_rows = conn.execute(
            """
            SELECT title, state, primary_device, SUM(duration_sec) AS secs
            FROM activity_segments
            WHERE started_at >= ? AND state != 'idle_or_away'
            GROUP BY title, state, primary_device
            ORDER BY secs DESC
            LIMIT 15
            """,
            (start_str,),
        ).fetchall()
        health_rows = conn.execute(
            """
            SELECT substr(created_at, 1, 10) AS day,
                   MAX(steps) AS max_steps,
                   ROUND(AVG(heart_rate_bpm)) AS avg_hr,
                   MAX(calories) AS max_calories
            FROM health_snapshots
            WHERE created_at >= ?
            GROUP BY day
            ORDER BY day DESC
            """,
            (start_str,),
        ).fetchall()
        return {
            "ok": True,
            "days": days_clamped,
            "since": start_str,
            "by_state_minutes": {r["state"]: round(int(r["secs"] or 0) / 60, 1) for r in state_rows},
            "by_device_minutes": {r["primary_device"]: round(int(r["secs"] or 0) / 60, 1) for r in dev_rows},
            "top_activities": [
                {
                    "title": r["title"],
                    "state": r["state"],
                    "device": r["primary_device"],
                    "minutes": round(int(r["secs"] or 0) / 60, 1),
                }
                for r in top_rows
            ],
            "daily_health": [dict(r) for r in health_rows],
        }
    finally:
        conn.close()


@app.get("/api/places")
async def get_places() -> Dict[str, Any]:
    conn = _db()
    try:
        rows = conn.execute("SELECT * FROM place_rules ORDER BY id DESC").fetchall()
        net = _current_host_context.get("network") or {}
        cur_mac = _normalize_mac(str(net.get("router_mac") or ""))
        return {
            "ok": True,
            "current_router_mac": cur_mac,
            "current_location_label": _resolve_place_label(conn, cur_mac) if cur_mac else "",
            "places": [dict(r) for r in rows],
        }
    finally:
        conn.close()


@app.post("/api/places")
async def save_place(req: PlaceRuleReq) -> Dict[str, Any]:
    label = req.label.strip()
    if not label:
        raise HTTPException(status_code=400, detail="地点名称不能为空")
    raw_mac = (req.router_mac or "").strip()
    if not raw_mac:
        net = _current_host_context.get("network") or {}
        raw_mac = str(net.get("router_mac") or "").strip()
        if not raw_mac:
            with contextlib.suppress(Exception):
                async with BridgeClient() as client:
                    ctx = await client.get_host_context()
                raw_mac = str(((ctx.get("network") or {}).get("router_mac")) or "").strip()
    norm_mac = _normalize_mac(raw_mac)
    if not norm_mac:
        raise HTTPException(status_code=400, detail="未检测到当前路由器 MAC 地址，请手动传入 router_mac")
    conn = _db()
    try:
        conn.execute(
            """
            INSERT INTO place_rules (router_mac, label, note, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(router_mac) DO UPDATE SET
                label = excluded.label,
                note = excluded.note
            """,
            (norm_mac, label, req.note.strip(), _now_str()),
        )
        conn.execute("UPDATE devices SET location_label = ? WHERE router_mac = ?", (label, norm_mac))
        conn.commit()
        rows = conn.execute("SELECT * FROM place_rules ORDER BY id DESC").fetchall()
        _current_mac_app["location_label"] = label
        return {"ok": True, "router_mac": norm_mac, "label": label, "places": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.delete("/api/places/{place_id}")
async def delete_place(place_id: int) -> Dict[str, Any]:
    conn = _db()
    try:
        conn.execute("DELETE FROM place_rules WHERE id = ?", (place_id,))
        conn.commit()
        rows = conn.execute("SELECT * FROM place_rules ORDER BY id DESC").fetchall()
        return {"ok": True, "places": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.post("/api/ingest/events")
async def ingest_events(req: IngestBatchReq) -> Dict[str, Any]:
    conn = _db()
    try:
        if req.device and req.device.get("device_id"):
            d = req.device
            _upsert_device(
                conn,
                device_id=str(d["device_id"]),
                name=str(d.get("name") or d["device_id"]),
                device_type=str(d.get("device_type") or "other"),
                platform=str(d.get("platform") or ""),
                status=str(d.get("status") or "online"),
                location_label=str(d.get("location_label") or ""),
                router_mac=str(d.get("router_mac") or ""),
                battery_percent=d.get("battery_percent"),
                meta=d.get("meta") if isinstance(d.get("meta"), dict) else None,
            )
        inserted = 0
        skipped = 0
        for ev in req.events:
            ended = (ev.ended_at or "").strip() or ev.started_at
            ev_id = (ev.event_id or "").strip() or None
            payload_s = json.dumps(ev.payload or {}, ensure_ascii=False)
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO telemetry_events (
                    event_id, device_id, source, event_type, app_name, bundle_id,
                    detail, category, location_label, started_at, ended_at, duration_sec, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev_id,
                    ev.device_id,
                    ev.source,
                    ev.event_type,
                    ev.app_name,
                    ev.bundle_id,
                    ev.detail,
                    ev.category,
                    ev.location_label,
                    ev.started_at,
                    ended,
                    max(0, int(ev.duration_sec)),
                    payload_s,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
            else:
                skipped += 1
        conn.commit()
        return {"ok": True, "inserted": inserted, "skipped": skipped, "total": len(req.events)}
    finally:
        conn.close()


@app.get("/api/apple/shared-status")
async def get_apple_shared_status() -> Dict[str, Any]:
    global _cached_apple_shared, _last_apple_shared_sync_at
    try:
        async with BridgeClient() as client:
            shared = await client.get_apple_shared_status()
        if shared.get("ok"):
            _cached_apple_shared = shared
            _last_apple_shared_sync_at = _now_dt()
            if shared.get("fda_granted") and (
                shared.get("screen_time_today") or shared.get("rmadmin_devices") or shared.get("biome_devices")
            ):
                conn = _db()
                try:
                    _ingest_apple_shared_data(conn, shared)
                finally:
                    conn.close()
    except Exception as exc:
        return {
            "ok": True,
            **_cached_apple_shared,
            "probe_error": str(exc),
            "setup_hint": "如需读取 iPhone 屏幕使用时间与跨设备专注模式，请在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」仅授权专用只读小程序 ~/Library/Application Support/PersonEvoke/PersonEvokeReader.app（Python 无需任何完全磁盘访问权限）。",
        }
    hint = (
        "专用只读小程序 PersonEvokeReader.app 已授权，跨设备屏幕使用时间与专注模式自动同步中（Python 保持零全盘权限）。"
        if _cached_apple_shared.get("fda_granted")
        else "当前 Python 保持零全盘权限。如需打通 iPhone 屏幕使用时间与跨设备专注模式，请在「系统设置 → 隐私与安全性 → 完全磁盘访问权限」仅添加专用只读小程序：~/Library/Application Support/PersonEvoke/PersonEvokeReader.app（记得关闭 python3.9 的权限）。"
    )
    return {"ok": True, **_cached_apple_shared, "setup_hint": hint}


@app.get("/api/agent/briefing")
async def get_agent_briefing() -> Dict[str, Any]:
    conn = _db()
    try:
        return {"ok": True, **_build_briefing_data(conn)}
    finally:
        conn.close()


@app.post("/api/agent/briefing/push")
async def push_agent_briefing() -> Dict[str, Any]:
    conn = _db()
    try:
        b = _build_briefing_data(conn)
    finally:
        conn.close()
    res = await _alert_band(
        title="Person Evoke 状态简报",
        message=f"{b['summary_line']}｜{b['recommendation']}",
        level="normal",
        source="agent",
    )
    return {"ok": True, "briefing": b, "push_result": res}


async def _apply_scene_impl(req: SceneApplyReq, push_rpk: bool = True) -> Dict[str, Any]:
    scene = (req.scene or "").strip().lower()
    if scene not in ("deep_focus", "daily", "rest"):
        raise HTTPException(status_code=400, detail="不支持的场景类型，应为 deep_focus / daily / rest")

    conn = _db()
    try:
        active_focus = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
        if scene == "deep_focus":
            cfg = _save_monitor_config(
                conn,
                {"active_scene": "deep_focus", "mac_monitor_enabled": True, "distraction_grace_sec": 20, "study_supervision_enabled": True},
            )
        elif scene == "daily":
            cfg = _save_monitor_config(
                conn,
                {"active_scene": "daily", "mac_monitor_enabled": True, "distraction_grace_sec": 45},
            )
        else:
            cfg = _save_monitor_config(conn, {"active_scene": "rest"})
    finally:
        conn.close()

    actions: List[str] = []
    dnd_enabled = scene in ("deep_focus", "rest")
    with contextlib.suppress(Exception):
        await band_manager.run(lambda band: band.set_dnd(dnd_enabled))
        actions.append(f"手环勿扰已{'开启' if dnd_enabled else '关闭'}")

    focus_res = None
    if scene == "deep_focus" and active_focus is None:
        focus_res = await _start_study_focus_impl(
            FocusStartReq(title="深度冲刺", planned_minutes=45, checkin_interval_min=20, grace_minutes=3, strictness="strict"),
            push_rpk=False,
        )
        actions.append("已启动 45 分钟严格专注")
    elif scene == "daily" and active_focus is not None and active_focus["title"] == "深度冲刺":
        await _stop_study_focus_impl(FocusStopReq(status="aborted", mark_task_completed=False), push_rpk=False)
        actions.append("已中止深度冲刺计时")
    elif scene == "rest" and active_focus is not None:
        await _stop_study_focus_impl(FocusStopReq(status="completed", mark_task_completed=False), push_rpk=False)
        actions.append("已结束当前专注")

    note_map = {
        "deep_focus": ("深度冲刺已启动", "已开启勿扰并激活防摸鱼（宽限 20 秒），专注冲刺！"),
        "daily": ("已切回日常办公", "手环勿扰已关闭，日常监控继续运行。"),
        "rest": ("进入午休勿扰模式", "手环已静音勿扰，好好放松休息。"),
    }
    title, msg = note_map[scene]
    with contextlib.suppress(Exception):
        await _alert_band(title, msg, level="gentle", source="agent")

    log_action("web", f"scene:{scene}", "ok", "; ".join(actions) or scene)
    _broadcast_event("scene_update", {"scene": scene, "config": cfg, "dnd_enabled": dnd_enabled})
    if push_rpk:
        asyncio.create_task(_sync_rpk_state_bg(alert_text=title))
    return {"ok": True, "scene": scene, "config": cfg, "actions": actions, "focus": focus_res}


@app.post("/api/scenes/apply")
async def apply_scene(req: SceneApplyReq) -> Dict[str, Any]:
    return await _apply_scene_impl(req, push_rpk=True)


async def _llm_fallback(text: str, conn: sqlite3.Connection) -> Optional[str]:
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    if not api_key:
        return None
    base_url = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    model = os.environ.get("LLM_MODEL", "gpt-4o-mini")
    brief = _build_briefing_data(conn)
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "你是 Person Evoke 手环智能监督助手。请结合当前状态用中文简短回复，不超过120字。",
            },
            {"role": "user", "content": f"当前状态：{json.dumps(brief, ensure_ascii=False)}\n用户指令：{text}"},
        ],
        "temperature": 0.4,
        "max_tokens": 220,
    }

    def _call() -> str:
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return str(data["choices"][0]["message"]["content"]).strip()

    try:
        return await asyncio.to_thread(_call)
    except Exception:
        return None


@app.post("/api/agent/command")
async def run_agent_command(req: AgentCommandReq) -> Dict[str, Any]:
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="请输入自然语言指令")
    low = text.lower()

    # 1. Check-in / extend / stop active focus
    if any(k in text for k in ("打卡", "签退", "已到", "checkin")):
        fmt = await _complete_active_checkin(source="agent_cmd")
        if not fmt:
            return {"ok": True, "action": "focus_checkin", "reply": "当前没有进行中的专注会话。"}
        await _push_focus_music_hud()
        return {"ok": True, "action": "focus_checkin", "reply": f"已为「{fmt['title']}」完成本次打卡，继续加油！"}

    ext_m = re.search(r"延长\s*(\d+)\s*分", text)
    if ext_m or "加时" in text:
        mins = int(ext_m.group(1)) if ext_m else 5
        fmt = await _extend_active_focus(mins, source="agent_cmd")
        if not fmt:
            return {"ok": True, "action": "focus_extend", "reply": "当前没有进行中的专注会话。"}
        await _push_focus_music_hud()
        return {"ok": True, "action": "focus_extend", "reply": f"已将「{fmt['title']}」延长 {mins} 分钟（共 {fmt['planned_minutes']} 分钟）。"}

    if any(k in text for k in ("结束专注", "停止专注", "完成专注", "stop focus")):
        res = await stop_study_focus(FocusStopReq(status="completed", mark_task_completed=False))
        return {"ok": True, "action": "focus_stop", "reply": "已结束当前专注会话。", "result": res}

    # 2. Scene switching
    if any(k in text for k in ("深度冲刺", "冲刺模式", "deep focus")):
        res = await apply_scene(SceneApplyReq(scene="deep_focus"))
        return {"ok": True, "action": "scene:deep_focus", "reply": "已进入「深度冲刺」模式（勿扰已开 + 45m严格专注）。", "result": res}
    if any(k in text for k in ("日常办公", "办公模式", "daily mode")):
        res = await apply_scene(SceneApplyReq(scene="daily"))
        return {"ok": True, "action": "scene:daily", "reply": "已切换至「日常办公」模式。", "result": res}
    if any(k in text for k in ("午休模式", "休息模式", "rest mode")):
        res = await apply_scene(SceneApplyReq(scene="rest"))
        return {"ok": True, "action": "scene:rest", "reply": "已进入「午休勿扰」模式。", "result": res}

    # 3. DND toggle
    if any(k in text for k in ("关闭勿扰", "取消勿扰", "勿扰关", "dnd off")):
        await band_manager.run(lambda b: b.set_dnd(False))
        log_action("agent_cmd", "dnd", "ok", "enabled=False")
        return {"ok": True, "action": "dnd:off", "reply": "已关闭手环勿扰模式。"}
    if any(k in text for k in ("开启勿扰", "打开勿扰", "勿扰开", "静音手环", "dnd on")):
        await band_manager.run(lambda b: b.set_dnd(True))
        log_action("agent_cmd", "dnd", "ok", "enabled=True")
        return {"ok": True, "action": "dnd:on", "reply": "已开启手环勿扰模式。"}

    # 4. Weather sync (e.g. "同步天气 上海" or "天气 北京")
    wm = re.search(r"(?:同步)?天气(?:\s+([^\s，。,.]+))?", text)
    if wm or "weather" in low:
        city = wm.group(1) if (wm and wm.group(1)) else None
        res = await _sync_weather_to_band(city=city, source="agent_cmd")
        w = res["weather"]
        return {
            "ok": True,
            "action": "weather_sync",
            "reply": f"已将 {w['city']} 实时天气（{w['current']['temp_c']}°C {w['current']['condition_text']}）同步到手环表盘。",
            "result": res,
        }

    # 5. Add band alarm (e.g. "明早 07:30 加个闹钟 起床" / "14:20 闹钟 喝水 工作日")
    tm = re.search(r"(\d{1,2}[:：]\d{1,2})", text)
    if tm and "闹钟" in text:
        hhmm_raw = tm.group(1).replace("：", ":")
        h, m, hhmm = _parse_hhmm(hhmm_raw)
        mode = "everyday"
        if "工作日" in text:
            mode = "workday"
        elif "周末" in text:
            mode = "custom"
        elif any(k in text for k in ("一次", "明天", "明早", "今天")):
            mode = "once"
        clean_label = re.sub(r"\d{1,2}[:：]\d{1,2}", "", text)
        for sw in ("加个闹钟", "新建闹钟", "设个闹钟", "定个闹钟", "闹钟", "工作日", "每天", "明天", "明早", "今天", "一次", "一个"):
            clean_label = clean_label.replace(sw, " ")
        label = clean_label.strip() or "Agent 闹钟"
        res = await band_manager.run(lambda b: b.add_alarm(hour=h, minute=m, label=label, mode=mode, week_days=0x60 if "周末" in text else 0))
        log_action("agent_cmd", "add_alarm", "ok", f"{hhmm} {label} {mode}")
        return {"ok": True, "action": "add_alarm", "reply": f"已添加手环闹钟 {hhmm}「{label}」({mode})。", "result": res}

    # 6. Start focus session (e.g. "专注 50 分钟 写论文 严格 开勿扰")
    if any(k in text for k in ("专注", "番茄", "学习", "focus")):
        dur_m = re.search(r"(\d+)\s*(?:分钟|分|min|m)", text, re.I)
        if not dur_m:
            hr_m = re.search(r"(\d+)\s*(?:小时|h)", text, re.I)
            planned = int(hr_m.group(1)) * 60 if hr_m else 25
        else:
            planned = int(dur_m.group(1))
        strictness = "strict" if "严格" in text else ("gentle" if "温和" in text else "normal")
        title_clean = re.sub(r"\d+\s*(?:分钟|分|小时|min|m|h)", "", text, flags=re.I)
        for sw in ("开启", "开始", "接下来", "开勿扰", "并开勿扰", "勿扰", "专注", "学习", "番茄", "严格", "温和", "标准", "模式"):
            title_clean = title_clean.replace(sw, " ")
        title = title_clean.strip(" ，。,.：:") or "深度专注学习"
        if "勿扰" in text:
            with contextlib.suppress(Exception):
                await band_manager.run(lambda b: b.set_dnd(True))
        res = await start_study_focus(FocusStartReq(title=title, planned_minutes=planned, checkin_interval_min=min(20, max(5, planned // 2)), strictness=strictness))
        return {"ok": True, "action": "focus_start", "reply": f"已开始「{title}」{planned} 分钟（{strictness}），已通知手环。", "result": res}

    # 7. Agent briefing / push
    if any(k in text for k in ("简报", "状态总结", "总结今天", "briefing")):
        if any(k in text for k in ("推", "发", "手环")):
            b = await push_agent_briefing()
            return {"ok": True, "action": "briefing_push", "reply": f"已将简报推送到手环：{b['briefing']['summary_line']}", "result": b}
        conn = _db()
        try:
            b = _build_briefing_data(conn)
        finally:
            conn.close()
        return {"ok": True, "action": "briefing", "reply": f"{b['summary_line']}｜建议：{b['recommendation']}", "result": b}

    # 8. Direct notification push
    nm = re.match(r"^(?:提醒我?|推送|发给手环|通知)[:：\s]*(.+)$", text)
    if nm:
        content = nm.group(1).strip()
        res = await _alert_band("Agent 指令提醒", content, level="normal", source="agent_cmd")
        return {"ok": True, "action": "notify", "reply": f"已推送至手环：{content}", "result": res}

    # 9. Optional LLM fallback
    conn = _db()
    try:
        llm_reply = await _llm_fallback(text, conn)
    finally:
        conn.close()
    if llm_reply:
        log_action("agent_cmd", "llm_chat", "ok", text[:80])
        return {"ok": True, "action": "llm", "reply": llm_reply}

    return {
        "ok": True,
        "action": "help",
        "reply": "常用指令：「专注45分钟 写论文」「07:30 闹钟 起床 工作日」「同步天气 上海」「开启勿扰」「深度冲刺」「推送简报」「提醒 喝水」",
    }


@app.get("/api/agent/overview")
async def agent_overview() -> Dict[str, Any]:
    conn = _db()
    try:
        cfg = _get_monitor_config(conn)
        snap = conn.execute("SELECT * FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
        active_focus = conn.execute(
            "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        tasks = conn.execute(
            "SELECT * FROM study_tasks WHERE status != 'completed' ORDER BY id DESC LIMIT 20"
        ).fetchall()
        events = conn.execute(
            "SELECT * FROM calendar_events WHERE enabled = 1 ORDER BY start_time ASC LIMIT 20"
        ).fetchall()
        routines = conn.execute(
            "SELECT * FROM routines WHERE enabled = 1 ORDER BY time ASC LIMIT 20"
        ).fetchall()
        logs = conn.execute("SELECT * FROM action_logs ORDER BY id DESC LIMIT 20").fetchall()
        return {
            "ok": True,
            "local_time": _now_str(),
            "monitor_config": cfg,
            "latest_snapshot": dict(snap) if snap else None,
            "active_focus": _format_focus_session(active_focus),
            "pending_study_tasks": [dict(t) for t in tasks],
            "upcoming_calendar_events": [dict(e) for e in events],
            "active_routines": [dict(r) for r in routines],
            "recent_logs": [dict(l) for l in logs],
        }
    finally:
        conn.close()


@app.post("/api/agent/alert")
async def agent_alert(req: AgentAlertReq) -> Dict[str, Any]:
    try:
        res = await _alert_band(
            title=req.title,
            message=req.message,
            level=req.level,
            source=req.source or "agent",
            app_name=req.app_name or "Person Evoke",
        )
        return res
    except Exception as exc:
        log_action(req.source or "agent", f"alert:{req.level}", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/logs")
async def get_logs(limit: int = 40, source: Optional[str] = None) -> Dict[str, Any]:
    conn = _db()
    try:
        lim = max(1, min(limit, 200))
        if source and source.strip() and source.strip() != "all":
            rows = conn.execute(
                "SELECT * FROM action_logs WHERE source = ? ORDER BY id DESC LIMIT ?",
                (source.strip(), lim),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM action_logs ORDER BY id DESC LIMIT ?", (lim,)
            ).fetchall()
        return {"ok": True, "logs": [dict(r) for r in rows]}
    finally:
        conn.close()


@app.get("/api/mcp-config")
async def mcp_config() -> Dict[str, Any]:
    project_dir = os.environ.get("PROJECT_DIR", "/path/to/person-evoke").rstrip("/")
    return {
        "ok": True,
        "config": {
            "mcpServers": {
                "person-evoke-band": {
                    "command": "docker",
                    "args": [
                        "run",
                        "--rm",
                        "-i",
                        "--add-host=host.docker.internal:host-gateway",
                        "--env-file",
                        f"{project_dir}/.env",
                        "-e",
                        f"BRIDGE_TOKEN=替换为_{project_dir}/.bridge_token_中的值",
                        "-v",
                        f"{project_dir}/data:/app/data",
                        "--entrypoint",
                        "python3",
                        "person-evoke:latest",
                        "/app/mcp_server.py",
                    ],
                }
            }
        },
    }


@app.on_event("shutdown")
async def _on_shutdown() -> None:
    with contextlib.suppress(Exception):
        await band_manager.close()
