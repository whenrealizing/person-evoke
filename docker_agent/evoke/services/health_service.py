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
        if s.get("steps") and int(s["steps"]) > 0:
            rows_to_upsert.append((ts, rec_at, "steps", float(s["steps"]), "daily"))
        if s.get("calories") and int(s["calories"]) > 0:
            rows_to_upsert.append((ts, rec_at, "calories", float(s["calories"]), "daily"))
        if s.get("distance_m") and int(s["distance_m"]) > 0:
            rows_to_upsert.append((ts, rec_at, "distance_m", float(s["distance_m"]), "daily"))

    workouts_saved = _extract_and_save_auto_workouts(conn, sync_res.get("daily_samples") or [], min_valid_ts)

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
    return {
        "metrics_saved": len(rows_to_upsert),
        "sleep_sessions_saved": sleep_saved,
        "workouts_saved": workouts_saved,
    }


def get_health_overview(
    conn: sqlite3.Connection, days: int = 7, limit: int = 200, *, end_date: Optional[datetime.date] = None,
) -> Dict[str, Any]:
    until = datetime.datetime.combine(end_date + datetime.timedelta(days=1), datetime.time()) if end_date else now_dt() + datetime.timedelta(seconds=1)
    end_ts = int(until.timestamp())
    cutoff_ts = end_ts - max(1, int(days)) * 86400
    lim = max(10, min(int(limit), 500))

    def _latest_metric(mtype: str) -> Optional[Dict[str, Any]]:
        r = conn.execute(
            "SELECT ts, recorded_at, value, source FROM health_metrics WHERE metric_type = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
            (mtype, end_ts),
        ).fetchone()
        return dict(r) if r else None

    def _series(mtype: str) -> List[Dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT ts, recorded_at, value, source
            FROM health_metrics
            WHERE metric_type = ? AND ts >= ? AND ts < ?
            ORDER BY ts DESC LIMIT ?
            """,
            (mtype, cutoff_ts, end_ts, lim),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    latest_hr = _latest_metric("heart_rate")
    if latest_hr is None:
        snap_hr = conn.execute(
            "SELECT created_at, heart_rate_bpm FROM health_snapshots WHERE heart_rate_bpm IS NOT NULL AND created_at < ? ORDER BY id DESC LIMIT 1",
            (str(until),),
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
        """SELECT * FROM sleep_sessions WHERE substr(wakeup_at, 1, 10) IN (
            SELECT DISTINCT substr(wakeup_at, 1, 10) FROM sleep_sessions WHERE wakeup_at < ? ORDER BY 1 DESC LIMIT 7
        ) ORDER BY wakeup_ts DESC""", (str(until),)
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


_SPORT_LABELS: Dict[str, str] = {
    "running": "户外跑步",
    "walking": "健走散步",
    "cycling": "骑行",
    "strength": "力量训练",
    "hiit": "间歇有氧",
    "swimming": "游泳",
    "yoga": "拉伸 / 瑜伽",
    "badminton": "球类运动",
    "other": "运动训练",
}


def _extract_and_save_auto_workouts(
    conn: sqlite3.Connection,
    daily_samples: List[Dict[str, Any]],
    min_valid_ts: int,
) -> int:
    """Detect sustained active movement bouts (>= 10 min) from minute-level band samples."""
    pts = [s for s in daily_samples if int(s.get("ts") or 0) >= min_valid_ts]
    if not pts:
        return 0
    pts.sort(key=lambda x: int(x["ts"]))

    bouts: List[List[Dict[str, Any]]] = []
    cur: List[Dict[str, Any]] = []
    gap_allowed = 180  # 3 min brief pause

    for s in pts:
        steps = int(s.get("steps") or 0)
        hr = int(s.get("heart_rate") or 0)
        active = steps >= 45 or (hr >= 115 and steps >= 15)
        if active:
            if cur and int(s["ts"]) - int(cur[-1]["ts"]) > gap_allowed:
                if len(cur) >= 10:
                    bouts.append(cur)
                cur = []
            cur.append(s)
        else:
            if cur and int(s["ts"]) - int(cur[-1]["ts"]) > gap_allowed:
                if len(cur) >= 10:
                    bouts.append(cur)
                cur = []
    if len(cur) >= 10:
        bouts.append(cur)

    saved = 0
    now_s = now_str()
    for bout in bouts:
        start_ts = int(bout[0]["ts"])
        end_ts = int(bout[-1]["ts"]) + 60
        dur_min = max(1, int(round((end_ts - start_ts) / 60)))
        started_at = ts_to_str(start_ts)
        ended_at = ts_to_str(end_ts)
        tot_steps = sum(int(x.get("steps") or 0) for x in bout)
        tot_cal = sum(int(x.get("calories") or 0) for x in bout)
        tot_dist = sum(int(x.get("distance_m") or 0) for x in bout)
        hrs = [int(x["heart_rate"]) for x in bout if x.get("heart_rate")]
        avg_hr = int(round(sum(hrs) / len(hrs))) if hrs else None
        max_hr = max(hrs) if hrs else None
        cadence = tot_steps / max(1, dur_min)
        sport_type = "running" if (cadence >= 130 or (avg_hr and avg_hr >= 135)) else "walking"
        title = _SPORT_LABELS.get(sport_type, "健走散步")

        exists = conn.execute(
            "SELECT id FROM workouts WHERE started_at = ? AND source = 'band_auto'",
            (started_at,),
        ).fetchone()
        if exists:
            conn.execute(
                """
                UPDATE workouts
                SET ended_at = ?, duration_min = ?, sport_type = ?, title = ?,
                    calories = ?, distance_m = ?, steps = ?, avg_hr = ?, max_hr = ?
                WHERE id = ?
                """,
                (ended_at, dur_min, sport_type, title, tot_cal, tot_dist, tot_steps, avg_hr, max_hr, exists["id"]),
            )
        else:
            conn.execute(
                """
                INSERT INTO workouts (
                    started_at, ended_at, duration_min, sport_type, title,
                    calories, distance_m, steps, avg_hr, max_hr, source, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'band_auto', '', ?)
                """,
                (started_at, ended_at, dur_min, sport_type, title, tot_cal, tot_dist, tot_steps, avg_hr, max_hr, now_s),
            )
        saved += 1
    return saved


def create_workout(
    conn: sqlite3.Connection,
    *,
    started_at: str = "",
    ended_at: str = "",
    duration_min: int = 30,
    sport_type: str = "running",
    title: str = "",
    calories: int = 0,
    distance_m: int = 0,
    steps: int = 0,
    avg_hr: Optional[int] = None,
    max_hr: Optional[int] = None,
    source: str = "ai_mcp",
    notes: str = "",
) -> Dict[str, Any]:
    now_s = now_str()
    dur = max(1, int(duration_min or 30))
    st = (started_at or "").strip() or now_s
    et = (ended_at or "").strip()
    if not et:
        try:
            dt = datetime.datetime.strptime(st[:19], "%Y-%m-%d %H:%M:%S")
            et = (dt + datetime.timedelta(minutes=dur)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            et = st
    stype = (sport_type or "other").strip().lower()
    t = (title or "").strip() or _SPORT_LABELS.get(stype, "运动训练")
    cur = conn.execute(
        """
        INSERT INTO workouts (
            started_at, ended_at, duration_min, sport_type, title,
            calories, distance_m, steps, avg_hr, max_hr, source, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            st,
            et,
            dur,
            stype,
            t,
            max(0, int(calories or 0)),
            max(0, int(distance_m or 0)),
            max(0, int(steps or 0)),
            int(avg_hr) if avg_hr is not None else None,
            int(max_hr) if max_hr is not None else None,
            (source or "ai_mcp").strip(),
            (notes or "").strip(),
            now_s,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM workouts WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def delete_workout(conn: sqlite3.Connection, workout_id: int) -> bool:
    cur = conn.execute("DELETE FROM workouts WHERE id = ?", (int(workout_id),))
    conn.commit()
    return cur.rowcount > 0


def get_workout_overview(conn: sqlite3.Connection, days: int = 7, *, end_date: Optional[datetime.date] = None) -> Dict[str, Any]:
    d_count = max(1, min(int(days), 30))
    today_dt = end_date or now_dt().date()
    dates = [(today_dt - datetime.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(d_count - 1, -1, -1)]
    today_str = dates[-1]
    start_date = dates[0]

    # Daily max from health_snapshots (band cumulative counters per day)
    snap_rows = conn.execute(
        """
        SELECT SUBSTR(created_at, 1, 10) AS d,
               MAX(steps) AS max_steps,
               MAX(COALESCE(calories, 0)) AS max_cal,
               MAX(COALESCE(standing_hours, 0)) AS max_stand
        FROM health_snapshots
        WHERE created_at >= ?
        GROUP BY SUBSTR(created_at, 1, 10)
        """,
        (f"{start_date} 00:00:00",),
    ).fetchall()
    snap_by_day = {r["d"]: dict(r) for r in snap_rows}

    # Minute-level sums from synced daily_details health_metrics
    metric_rows = conn.execute(
        """
        SELECT SUBSTR(recorded_at, 1, 10) AS d,
               metric_type,
               SUM(value) AS total_val,
               COUNT(*) AS active_mins
        FROM health_metrics
        WHERE metric_type IN ('steps', 'calories', 'distance_m')
          AND recorded_at >= ?
        GROUP BY SUBSTR(recorded_at, 1, 10), metric_type
        """,
        (f"{start_date} 00:00:00",),
    ).fetchall()
    metric_by_day: Dict[str, Dict[str, float]] = {}
    active_min_by_day: Dict[str, int] = {}
    for r in metric_rows:
        d = r["d"]
        metric_by_day.setdefault(d, {})[r["metric_type"]] = float(r["total_val"] or 0)
        if r["metric_type"] == "steps":
            active_min_by_day[d] = int(r["active_mins"] or 0)

    # Recorded workout sessions
    w_rows = conn.execute(
        "SELECT * FROM workouts WHERE started_at >= ? AND started_at < ? ORDER BY started_at DESC LIMIT 60",
        (f"{start_date} 00:00:00", str(today_dt + datetime.timedelta(days=1))),
    ).fetchall()
    workouts = [dict(r) for r in w_rows]
    w_by_day: Dict[str, Dict[str, int]] = {}
    for w in workouts:
        d = str(w["started_at"] or "")[:10]
        cur = w_by_day.setdefault(d, {"minutes": 0, "count": 0, "calories": 0, "distance_m": 0, "steps": 0})
        cur["minutes"] += int(w.get("duration_min") or 0)
        cur["count"] += 1
        cur["calories"] += int(w.get("calories") or 0)
        cur["distance_m"] += int(w.get("distance_m") or 0)
        cur["steps"] += int(w.get("steps") or 0)

    daily_series: List[Dict[str, Any]] = []
    for d in dates:
        sn = snap_by_day.get(d, {})
        mm = metric_by_day.get(d, {})
        wd = w_by_day.get(d, {})
        steps = max(int(sn.get("max_steps") or 0), int(round(mm.get("steps") or 0)), int(wd.get("steps") or 0))
        calories = max(int(sn.get("max_cal") or 0), int(round(mm.get("calories") or 0)), int(wd.get("calories") or 0))
        distance_m = max(int(round(mm.get("distance_m") or 0)), int(wd.get("distance_m") or 0))
        if distance_m == 0 and steps > 0:
            distance_m = int(round(steps * 0.72))  # ~0.72m average stride fallback
        standing_hours = int(sn.get("max_stand") or 0)
        active_minutes = max(int(wd.get("minutes") or 0), int(active_min_by_day.get(d) or 0))
        daily_series.append({
            "date": d,
            "steps_recorded": sn.get("max_steps") is not None or "steps" in mm or steps > 0,
            "steps": steps,
            "calories": calories,
            "distance_m": distance_m,
            "distance_km": round(distance_m / 1000.0, 2),
            "standing_hours": standing_hours,
            "active_minutes": active_minutes,
            "workout_minutes": int(wd.get("minutes") or 0),
            "workout_count": int(wd.get("count") or 0),
        })

    today_summary = dict(daily_series[-1]) if daily_series else {
        "date": today_str,
        "steps": 0,
        "calories": 0,
        "distance_m": 0,
        "distance_km": 0.0,
        "standing_hours": 0,
        "active_minutes": 0,
        "workout_minutes": 0,
        "workout_count": 0,
    }
    today_summary["goal_steps"] = 8000
    today_summary["steps_pct"] = min(100, int(round((today_summary["steps"] / 8000.0) * 100))) if today_summary["steps"] else 0

    return {
        "days": d_count,
        "today": today_summary,
        "daily_series": daily_series,
        "workouts": workouts,
        "total_workouts": len(workouts),
        "total_workout_minutes": sum(int(w.get("duration_min") or 0) for w in workouts),
    }


def get_daily_rhythm_correlation(conn: sqlite3.Connection, date_str: Optional[str] = None) -> Dict[str, Any]:
    """Build 24-hour aligned physiology (HR/stress/sleep) x movement (steps) x screen focus tracks."""
    target = (date_str or now_dt().strftime("%Y-%m-%d"))[:10]
    day_start = f"{target} 00:00:00"
    day_end = f"{target} 23:59:59"

    # 24 hourly buckets (0..23)
    hours: List[Dict[str, Any]] = [
        {
            "hour": h,
            "label": f"{h:02d}:00",
            "avg_hr": None,
            "avg_stress": None,
            "steps": 0,
            "focus_min": 0.0,
            "study_min": 0.0,
            "distraction_min": 0.0,
            "neutral_min": 0.0,
            "sleep_min": 0.0,
            "top_app": "",
        }
        for h in range(24)
    ]

    # 1. Physiology (HR, stress, steps) from health_metrics
    hr_by_h: Dict[int, List[float]] = {}
    st_by_h: Dict[int, List[float]] = {}
    hm_rows = conn.execute(
        """
        SELECT recorded_at, metric_type, value
        FROM health_metrics
        WHERE recorded_at >= ? AND recorded_at <= ?
          AND metric_type IN ('heart_rate', 'stress', 'steps')
        """,
        (day_start, day_end),
    ).fetchall()
    for r in hm_rows:
        try:
            h = int(str(r["recorded_at"])[11:13])
            if not (0 <= h < 24):
                continue
        except Exception:
            continue
        mt = r["metric_type"]
        val = float(r["value"])
        if mt == "heart_rate":
            hr_by_h.setdefault(h, []).append(val)
        elif mt == "stress":
            st_by_h.setdefault(h, []).append(val)
        elif mt == "steps":
            hours[h]["steps"] += int(round(val))

    # Fallback HR & step deltas from health_snapshots if health_metrics is sparse
    snap_rows = conn.execute(
        "SELECT created_at, heart_rate_bpm, steps, stress_score FROM health_snapshots WHERE created_at >= ? AND created_at <= ? ORDER BY created_at ASC",
        (day_start, day_end),
    ).fetchall()
    prev_steps: Optional[int] = None
    for r in snap_rows:
        try:
            h = int(str(r["created_at"])[11:13])
            if not (0 <= h < 24):
                continue
        except Exception:
            continue
        if r["heart_rate_bpm"] is not None:
            hr_by_h.setdefault(h, []).append(float(r["heart_rate_bpm"]))
        if r["stress_score"] is not None:
            st_by_h.setdefault(h, []).append(float(r["stress_score"]))
        if r["steps"] is not None:
            cur_st = int(r["steps"])
            if prev_steps is not None and cur_st > prev_steps and hours[h]["steps"] == 0:
                hours[h]["steps"] += cur_st - prev_steps
            elif prev_steps is None and cur_st > 0 and hours[h]["steps"] == 0:
                hours[h]["steps"] += cur_st
            prev_steps = cur_st

    for h in range(24):
        if hr_by_h.get(h):
            hours[h]["avg_hr"] = int(round(sum(hr_by_h[h]) / len(hr_by_h[h])))
        if st_by_h.get(h):
            hours[h]["avg_stress"] = int(round(sum(st_by_h[h]) / len(st_by_h[h])))

    # 2. Sleep spans overlapping target day
    sleep_spans: List[Dict[str, Any]] = []
    sl_rows = conn.execute(
        "SELECT bed_at, wakeup_at, total_minutes, deep_minutes, rem_minutes FROM sleep_sessions WHERE wakeup_at LIKE ? OR bed_at LIKE ? ORDER BY bed_ts ASC",
        (f"{target}%", f"{target}%"),
    ).fetchall()
    day_dt0 = datetime.datetime.strptime(day_start, "%Y-%m-%d %H:%M:%S")
    day_dt1 = datetime.datetime.strptime(day_end, "%Y-%m-%d %H:%M:%S")
    for s in sl_rows:
        try:
            b_dt = datetime.datetime.strptime(str(s["bed_at"])[:19], "%Y-%m-%d %H:%M:%S")
            w_dt = datetime.datetime.strptime(str(s["wakeup_at"])[:19], "%Y-%m-%d %H:%M:%S")
        except Exception:
            continue
        s0 = max(b_dt, day_dt0)
        s1 = min(w_dt, day_dt1)
        if s1 <= s0:
            continue
        start_min = int((s0 - day_dt0).total_seconds() // 60)
        end_min = int((s1 - day_dt0).total_seconds() // 60)
        sleep_spans.append({
            "start_min": start_min,
            "end_min": end_min,
            "bed_at": s["bed_at"],
            "wakeup_at": s["wakeup_at"],
            "total_minutes": s["total_minutes"],
        })
        for h in range(24):
            h0 = h * 60
            h1 = (h + 1) * 60
            ov = max(0, min(end_min, h1) - max(start_min, h0))
            if ov > 0:
                hours[h]["sleep_min"] += ov

    # Attribute cross-hour samples only to the seconds inside each hour.
    from evoke.db import db
    from evoke.services.focus_stats import activity_details, activity_spans, summarize

    start = datetime.datetime.fromisoformat(day_start)
    hour = datetime.timedelta(hours=1)
    spans, _, _ = activity_spans(conn, start, start + 24 * hour, db.get_monitor_config(conn))
    hourly = [[] for _ in hours]
    for begin, end, bucket, name in spans:
        while begin < end:
            edge = min(end, start + (begin.hour + 1) * hour)
            hourly[begin.hour].append((begin, edge, bucket, name))
            begin = edge
    for h, parts in enumerate(hourly):
        stats = summarize(parts)
        top = stats["top_build"] + stats["top_study"] + stats["top_distraction"]
        hours[h].update(activities=activity_details(parts), focus_min=stats["focus_minutes"], study_min=stats["study_minutes"],
                        distraction_min=stats["distraction_minutes"], neutral_min=stats["neutral_minutes"],
                        mixed_min=stats["mixed_minutes"],
                        top_app=max(top, key=lambda item: item["minutes"])["app_name"] if top else "")

    # 4. Compute 3 crisp correlation takeaways
    peak_focus_h = max(hours, key=lambda x: x["focus_min"])
    peak_dist_h = max(hours, key=lambda x: x["distraction_min"])
    peak_move_h = max(hours, key=lambda x: x["steps"])

    insights: List[Dict[str, str]] = []
    if peak_focus_h["focus_min"] >= 5:
        hr_note = f"，当时平均心率 {peak_focus_h['avg_hr']} bpm" if peak_focus_h["avg_hr"] else ""
        insights.append({
            "kind": "ok",
            "title": "投入最多的小时",
            "value": f"{peak_focus_h['hour']:02d}:00 - {(peak_focus_h['hour'] + 1) % 24:02d}:00",
            "detail": f"专注 {peak_focus_h['focus_min']}m{hr_note}" + (f" · 主力 {peak_focus_h['top_app']}" if peak_focus_h["top_app"] else ""),
        })
    else:
        insights.append({
            "kind": "blue",
            "title": "投入最多的小时",
            "value": "暂无明显峰值",
            "detail": "暂无单小时累计满 5 分钟的投入记录。",
        })

    if peak_dist_h["distraction_min"] >= 3:
        st_note = f"，压力 {peak_dist_h['avg_stress']}" if peak_dist_h["avg_stress"] else ""
        insights.append({
            "kind": "warn",
            "title": "分心最多的小时",
            "value": f"{peak_dist_h['hour']:02d}:00 - {(peak_dist_h['hour'] + 1) % 24:02d}:00",
            "detail": f"分心 {peak_dist_h['distraction_min']}m{st_note}" + (f" · 主要流向 {peak_dist_h['top_app']}" if peak_dist_h["top_app"] else ""),
        })
    else:
        insights.append({
            "kind": "ok",
            "title": "分心控制状态",
            "value": "未见明显峰值" if spans else "暂无屏幕记录",
            "detail": "暂无单小时累计满 3 分钟的分心记录。",
        })

    if peak_move_h["steps"] >= 200:
        insights.append({
            "kind": "indigo",
            "title": "体能活跃高峰",
            "value": f"{peak_move_h['hour']:02d}:00 ({peak_move_h['steps']} 步)",
            "detail": "适度走动有助于恢复后续专注力，建议久坐 60 分钟起身活动。",
        })
    else:
        insights.append({
            "kind": "warn",
            "title": "步数记录",
            "value": f"累计 {sum(x['steps'] for x in hours)} 步",
            "detail": "步数可能尚未同步，无法据此判断久坐时长。",
        })

    return {
        "date": target,
        "hours": hours,
        "sleep_spans": sleep_spans,
        "insights": insights,
    }
