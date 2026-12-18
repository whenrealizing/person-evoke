from __future__ import annotations

import datetime
import json
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

from evoke.services.band_manager import band_manager
from evoke.state import app_state
from evoke.utils import normalize_mac, now_dt, now_str, parse_hhmm, ts_to_str


def upsert_device_row(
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
    seen = now_str() if last_seen_at is None else str(last_seen_at)
    norm_mac = normalize_mac(router_mac)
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
            last_seen_at = CASE
                WHEN excluded.last_seen_at = '' THEN devices.last_seen_at
                WHEN devices.last_seen_at = '' OR excluded.last_seen_at > devices.last_seen_at THEN excluded.last_seen_at
                ELSE devices.last_seen_at
            END,
            meta_json = CASE WHEN excluded.meta_json != '{}' THEN excluded.meta_json ELSE devices.meta_json END
        """,
        (device_id, name, device_type, platform, status, location_label, norm_mac, battery_percent, seen, meta_str),
    )


def save_synced_health_data(conn: sqlite3.Connection, sync_res: Dict[str, Any]) -> Dict[str, Any]:
    min_valid_ts = 1577836800  # 2020-01-01 00:00:00 UTC
    rows_to_upsert: List[Tuple[int, str, str, float, str]] = []

    for s in sync_res.get("daily_samples") or []:
        ts = int(s["ts"])
        if ts < min_valid_ts:
            continue
        rec_at = ts_to_str(ts)
        if s.get("heart_rate") is not None:
            rows_to_upsert.append((ts, rec_at, "heart_rate", float(s["heart_rate"]), "daily"))
        if s.get("spo2") is not None:
            rows_to_upsert.append((ts, rec_at, "spo2", float(s["spo2"]), "daily"))
        if s.get("stress") is not None:
            rows_to_upsert.append((ts, rec_at, "stress", float(s["stress"]), "daily"))

    for s in sync_res.get("manual_samples") or []:
        ts = int(s["ts"])
        if ts < min_valid_ts:
            continue
        rec_at = ts_to_str(ts)
        metric = str(s.get("metric") or "")
        if metric in ("heart_rate", "spo2", "stress", "temperature"):
            rows_to_upsert.append((ts, rec_at, metric, float(s["value"]), "manual"))

    sleep_saved = 0
    now_s = now_str()
    for sess in sync_res.get("sleep_sessions") or []:
        bed_ts = int(sess["bed_ts"])
        wakeup_ts = int(sess["wakeup_ts"])
        if bed_ts < min_valid_ts or wakeup_ts < min_valid_ts:
            continue
        for ts_i, v_i in sess.get("hr_samples") or []:
            if int(ts_i) >= min_valid_ts:
                rows_to_upsert.append((int(ts_i), ts_to_str(ts_i), "heart_rate", float(v_i), "sleep"))
        for ts_i, v_i in sess.get("spo2_samples") or []:
            if int(ts_i) >= min_valid_ts:
                rows_to_upsert.append((int(ts_i), ts_to_str(ts_i), "spo2", float(v_i), "sleep"))
        for ts_i, v_i in sess.get("respiratory_samples") or []:
            if int(ts_i) >= min_valid_ts:
                rows_to_upsert.append((int(ts_i), ts_to_str(ts_i), "respiratory_rate", float(v_i), "sleep"))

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
                ts_to_str(bed_ts),
                wakeup_ts,
                ts_to_str(wakeup_ts),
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


def get_health_overview(conn: sqlite3.Connection, days: int = 7, limit: int = 200) -> Dict[str, Any]:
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


def save_health_snapshot(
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
    created_at = now_str()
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
            upsert_device_row(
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


def in_active_hours(now: datetime.datetime, start_hhmm: str, end_hhmm: str) -> bool:
    try:
        sh, sm, _ = parse_hhmm(start_hhmm)
        eh, em, _ = parse_hhmm(end_hhmm)
    except ValueError:
        return True
    cur_m = now.hour * 60 + now.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em
    if start_m <= end_m:
        return start_m <= cur_m <= end_m
    return cur_m >= start_m or cur_m <= end_m


def evaluate_snapshot_anomalies(
    conn: sqlite3.Connection, snap: Dict[str, Any], cfg: Dict[str, Any]
) -> List[Dict[str, str]]:
    alerts: List[Dict[str, str]] = []
    cooldown = int(cfg.get("alert_cooldown_min", 15))
    bat = snap.get("battery_percent")
    charging = bool(snap.get("charging"))
    if bat is not None and not charging and bat <= int(cfg.get("battery_low_threshold", 20)):
        if app_state.can_fire_rule("battery_low", cooldown):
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
        if hr >= int(cfg.get("hr_high_threshold", 120)) and app_state.can_fire_rule("hr_high", cooldown):
            alerts.append(
                {
                    "rule": "hr_high",
                    "level": "urgent",
                    "title": "心率偏高预警",
                    "message": f"监测到心率 {hr} bpm，高于阈值 {cfg['hr_high_threshold']}，请深呼吸休息。",
                }
            )
        elif hr <= int(cfg.get("hr_low_threshold", 45)) and app_state.can_fire_rule("hr_low", cooldown):
            alerts.append(
                {
                    "rule": "hr_low",
                    "level": "urgent",
                    "title": "心率偏低预警",
                    "message": f"监测到心率 {hr} bpm，低于阈值 {cfg['hr_low_threshold']}，请留意身体状态。",
                }
            )

    now = now_dt()
    sed_min = int(cfg.get("sedentary_alert_min", 60))
    if (
        sed_min > 0
        and snap.get("steps") is not None
        and in_active_hours(
            now,
            str(cfg.get("active_hours_start", "08:30")),
            str(cfg.get("active_hours_end", "22:30")),
        )
    ):
        cutoff = (now - datetime.timedelta(minutes=sed_min)).strftime("%Y-%m-%d %H:%M:%S")
        old_row = conn.execute(
            "SELECT steps, created_at FROM health_snapshots WHERE created_at <= ? AND steps IS NOT NULL ORDER BY id DESC LIMIT 1",
            (cutoff,),
        ).fetchone()
        if old_row is not None:
            delta = int(snap["steps"]) - int(old_row["steps"])
            if 0 <= delta < 15 and app_state.can_fire_rule("sedentary_steps", cooldown):
                alerts.append(
                    {
                        "rule": "sedentary_steps",
                        "level": "normal",
                        "title": "久坐未活动提醒",
                        "message": f"过去 {sed_min} 分钟步数几乎无增长（+{delta} 步），起来走动喝口水吧！",
                    }
                )
    return alerts
