from __future__ import annotations

import datetime
import json
import re
import sqlite3
import urllib.parse
from typing import Any, Dict, List, Optional, Set, Tuple

from evoke.services.activity_storage import day_bounds, cached_segments, save_segments
from evoke.db import db, is_ios_system_noise, purge_noisy_apple_telemetry
from evoke.services.activity_labels import LISTENING_IDS, identify_activity
from evoke.services.band_manager import band_manager
from evoke.services.health_service import get_health_overview, upsert_device_row
from evoke.services.study_service import format_focus_session
from evoke.state import app_state
from evoke.utils import normalize_mac, now_dt, now_str

_IOS_APP_LABELS: Dict[str, str] = {
    **dict.fromkeys(LISTENING_IDS, "每日英语听力"),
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
    "com.xiaomi.miwatch.pro": "小米运动健康",
    "com.czzhao.binance": "Binance",
    "com.bytedance.ee.lark": "飞书",
    "com.google.gemini": "Gemini",
    "com.360buy.jdmobile": "京东",
    "com.taobao.fleamarket": "闲鱼",
    "com.apple.DocumentsApp": "文件",
    "com.autonavi.amap": "高德地图",
    "ph.telegra.Telegraph": "Telegram",
    "com.apple.iBooks": "图书",
    "com.apple.books": "图书",
    "com.gingerlabs.Notability": "Notability",
    "com.goodnotesapp.x": "GoodNotes",
    "com.goodnotes.GoodNotes": "GoodNotes",
    "com.apple.freeform": "无边记",
    "com.notion.id": "Notion",
    "md.obsidian": "Obsidian",
    "com.tencent.weread": "微信读书",
    "com.apple.mobilemail": "邮件",
    "com.apple.mobilecal": "日历",
    "com.apple.reminders": "提醒事项",
    "com.apple.Music": "Apple Music",
    "com.apple.tv": "Apple TV",
    "com.apple.podcasts": "播客",
    "com.meituan.imeituan": "美团",
    "com.dianping.dpscope": "大众点评",
    "com.zhiliaoapp.musically": "TikTok",
    "com.burbn.instagram": "Instagram",
    "com.hammerandchisel.discord": "Discord",
}
_IOS_APP_LABELS_LOWER: Dict[str, str] = {k.lower(): v for k, v in _IOS_APP_LABELS.items()}

_STATE_PRIORITY: Dict[str, int] = {
    "distraction": 5,
    "focus": 4,
    "workout": 4,
    "neutral": 3,
    "sleep": 2,
    "idle_or_away": 1,
}

_DEVICE_TYPE_ORDER: Dict[str, int] = {
    "desktop": 0,
    "phone": 1,
    "tablet": 2,
    "wearable": 3,
    "device": 4,
}


def classify_mac_app(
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

    if identify_activity(label, bundle_id, tab_title) == "english":
        return "focus", "每日英语听力"

    tab_hay = f"{tab_url} {tab_title}".lower().strip()
    if tab_hay:
        url_bl = [x.strip().lower() for x in str(cfg.get("distraction_url_blacklist", "")).split(",") if x.strip()]
        if any(kw in tab_hay for kw in url_bl):
            return "distraction", label
        url_wl = [x.strip().lower() for x in str(cfg.get("focus_url_whitelist", "")).split(",") if x.strip()]
        if any(kw in tab_hay for kw in url_wl):
            return "focus", label

    app_low = (app_name or "").strip().lower()
    hay = f"{app_name} {bundle_id}".lower()
    if not hay.strip():
        return "neutral", label

    def _kw_match(kw: str) -> bool:
        if len(kw) <= 1:
            return app_low == kw
        return kw in hay

    bl = [x.strip().lower() for x in str(cfg.get("distraction_blacklist", "")).split(",") if x.strip()]
    for kw in bl:
        if _kw_match(kw):
            return "distraction", label
    wl = [x.strip().lower() for x in str(cfg.get("focus_whitelist", "")).split(",") if x.strip()]
    for kw in wl:
        if _kw_match(kw):
            return "focus", label
    return "neutral", label


def resolve_place_label(conn: sqlite3.Connection, router_mac: str) -> str:
    norm = normalize_mac(router_mac)
    if not norm:
        return ""
    row = conn.execute("SELECT label FROM place_rules WHERE router_mac = ?", (norm,)).fetchone()
    return str(row["label"]) if row else ""


def format_device_row(d: Dict[str, Any]) -> Dict[str, Any]:
    item = dict(d)
    if "meta_json" in item:
        try:
            item["meta"] = json.loads(item.pop("meta_json", "{}") or "{}")
        except Exception:
            item["meta"] = {}
    elif not isinstance(item.get("meta"), dict):
        item["meta"] = {}

    dev_id = str(item.get("device_id") or "")
    raw_name = str(item.get("name") or "").strip()
    alias = str(item.get("alias") or "").strip()
    custom_type = str(item.get("custom_type") or "").strip()
    raw_type = str(item.get("device_type") or "device").strip()
    effective_type = custom_type or raw_type or "device"
    hidden = bool(item.get("hidden"))

    if alias:
        display_name = alias
    elif dev_id == "mac-local":
        display_name = re.sub(r"\.local$", "", raw_name, flags=re.IGNORECASE) or "Mac"
    elif dev_id.startswith("apple-"):
        short_id = dev_id.replace("apple-", "", 1)[:4].upper()
        type_label = {
            "phone": "iPhone",
            "tablet": "iPad",
            "desktop": "Mac",
            "wearable": "Watch",
        }.get(effective_type, "Apple 设备")
        if not raw_name or raw_name in ("iPhone", "iPhone / Apple 设备") or raw_name.startswith("Apple 设备"):
            display_name = f"{type_label} · {short_id}"
        else:
            display_name = raw_name
    else:
        display_name = raw_name or dev_id

    item["alias"] = alias
    item["custom_type"] = custom_type
    item["effective_type"] = effective_type
    item["hidden"] = hidden
    item["display_name"] = display_name
    return item


def compute_presence(host_ctx: Dict[str, Any], band_connected: bool, idle_threshold: int) -> Dict[str, Any]:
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


def is_local_mac_apple_device(raw_dev: str, device_name: str = "", platform: str = "") -> bool:
    rd = (raw_dev or "").strip().lower()
    if rd in ("", "local"):
        return True
    dn = (device_name or "").strip().lower()
    plat = (platform or "").strip().lower()
    host_full = str(app_state.current_host_context.get("hostname") or "").strip().lower()
    host_short = host_full.split(".")[0] if host_full else ""
    if host_short and dn and (dn == host_short or dn == host_full or host_short.replace("-", " ") in dn.replace("’", "'")):
        return True
    if "mac studio" in dn and plat in ("", "macos", "mac"):
        return True
    return False


def infer_apple_device_kind(device_name: str, platform: str = "") -> Tuple[str, str]:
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


def ingest_apple_shared_data(conn: sqlite3.Connection, shared: Dict[str, Any]) -> int:
    if not shared or not shared.get("fda_granted"):
        return 0
    cfg = db.get_monitor_config(conn)
    today_str = now_dt().strftime("%Y-%m-%d")
    now_s = now_str()
    inserted = 0

    conn.execute("DELETE FROM telemetry_events WHERE device_id = 'mac-local' AND source = 'apple_knowledge_c'")
    purge_noisy_apple_telemetry(conn)

    active_dev_ids: Set[str] = set()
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
        if is_ios_system_noise(bundle_id, domain):
            continue
        if is_local_mac_apple_device(raw_dev, dev_name, plat_raw):
            continue

        dtype, plat = infer_apple_device_kind(dev_name, plat_raw)
        dev_id = f"apple-{raw_dev[:12].lower()}"
        active_dev_ids.add(dev_id)
        last_at = str(item.get("last_at") or now_s)
        first_at = str(item.get("first_at") or f"{today_str} 00:00:00")
        default_name = dev_name if (dev_name and dev_name not in ("iPhone", "iPhone / Apple 设备")) else f"Apple 设备 · {raw_dev[:4].upper()}"
        upsert_device_row(
            conn,
            device_id=dev_id,
            name=default_name,
            device_type=dtype,
            platform=plat,
            status="synced",
            last_seen_at=last_at,
            meta={"apple_device_id": raw_dev},
        )
        friendly = _IOS_APP_LABELS_LOWER.get(bundle_id.lower(), "") if bundle_id else ""
        short_name = friendly or domain or (bundle_id.split(".")[-1] if "." in bundle_id else bundle_id)
        cat, label = classify_mac_app(short_name, bundle_id, cfg, tab_url=f"https://{domain}" if domain else "")
        src_tag = str(item.get("source") or "knowledge_c")
        ev_id = f"st_{src_tag}_{dev_id}_{first_at}_{app_token}"
        cur = conn.execute(
            """
            INSERT INTO telemetry_events (
                event_id, device_id, source, event_type, app_name, bundle_id,
                detail, category, location_label, started_at, ended_at, duration_sec, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(event_id) DO UPDATE SET
                app_name = excluded.app_name,
                category = excluded.category,
                ended_at = excluded.ended_at,
                duration_sec = excluded.duration_sec,
                payload_json = excluded.payload_json
            WHERE telemetry_events.app_name != excluded.app_name
               OR telemetry_events.category != excluded.category
               OR telemetry_events.ended_at != excluded.ended_at
               OR telemetry_events.duration_sec != excluded.duration_sec
               OR telemetry_events.payload_json != excluded.payload_json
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

    for dev in list(shared.get("rmadmin_devices") or []) + list(shared.get("biome_devices") or []):
        raw_dev = str(dev.get("device_id") or "").strip()
        dev_name = str(dev.get("device_name") or "").strip()
        plat_raw = str(dev.get("platform") or "").strip()
        if not raw_dev or is_local_mac_apple_device(raw_dev, dev_name, plat_raw):
            continue
        dtype, plat = infer_apple_device_kind(dev_name, plat_raw)
        dev_id = f"apple-{raw_dev[:12].lower()}"
        default_name = dev_name if (dev_name and dev_name not in ("iPhone", "iPhone / Apple 设备")) else f"Apple 设备 · {raw_dev[:4].upper()}"
        last_ev_at = str(dev.get("last_event_at") or "").strip()
        upsert_device_row(
            conn,
            device_id=dev_id,
            name=default_name,
            device_type=dtype,
            platform=plat,
            status="synced" if dev_id in active_dev_ids else "idle",
            last_seen_at=last_ev_at,
            meta={"apple_device_id": raw_dev, "model": dev.get("model", "")},
        )
    conn.commit()
    return inserted


def parse_ts_safe(ts: str) -> Optional[datetime.datetime]:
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


def merge_intervals(
    intervals: List[Tuple[datetime.datetime, datetime.datetime]],
) -> List[Tuple[datetime.datetime, datetime.datetime]]:
    valid = sorted((s, e) for s, e in intervals if e > s)
    if not valid:
        return []
    merged: List[Tuple[datetime.datetime, datetime.datetime]] = [valid[0]]
    for s, e in valid[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            if e > pe:
                merged[-1] = (ps, e)
        else:
            merged.append((s, e))
    return merged


def subtract_intervals(
    base: Tuple[datetime.datetime, datetime.datetime],
    cuts: List[Tuple[datetime.datetime, datetime.datetime]],
) -> List[Tuple[datetime.datetime, datetime.datetime]]:
    bs, be = base
    if be <= bs:
        return []
    if not cuts:
        return [(bs, be)]
    out: List[Tuple[datetime.datetime, datetime.datetime]] = []
    cur = bs
    for cs, ce in cuts:
        if ce <= cur:
            continue
        if cs >= be:
            break
        if cs > cur:
            out.append((cur, min(cs, be)))
        if ce > cur:
            cur = ce
        if cur >= be:
            break
    if cur < be:
        out.append((cur, be))
    return out


def sum_intervals_sec(intervals: List[Tuple[datetime.datetime, datetime.datetime]]) -> float:
    return sum((e - s).total_seconds() for s, e in merge_intervals(intervals))


def load_device_map(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM devices ORDER BY last_seen_at DESC").fetchall()
    return {str(r["device_id"]): format_device_row(dict(r)) for r in rows}


def enrich_devices_list(
    conn: sqlite3.Connection,
    today_prefix: Optional[str] = None,
    now_dt_val: Optional[datetime.datetime] = None,
) -> List[Dict[str, Any]]:
    now_dt_val = now_dt_val or now_dt()
    today_prefix = today_prefix or now_dt_val.strftime("%Y-%m-%d")
    bounds = day_bounds(today_prefix)

    dev_rows = conn.execute("SELECT * FROM devices ORDER BY last_seen_at DESC").fetchall()
    te_rows = conn.execute(
        """
        SELECT device_id, event_type, app_name, bundle_id, category, started_at, ended_at, duration_sec
        FROM telemetry_events
        WHERE started_at >= ? AND started_at < ? AND event_type != 'health'
        ORDER BY ended_at ASC, id ASC
        """,
        bounds,
    ).fetchall()

    earliest_mac_te: Optional[str] = None
    for r in te_rows:
        if str(r["device_id"] or "") == "mac-local" and r["event_type"] in ("app_usage", "idle", "screen_lock"):
            earliest_mac_te = str(r["started_at"] or "")
            break

    if earliest_mac_te:
        aa_rows = conn.execute(
            "SELECT created_at, app_name, category, duration_sec FROM app_activity WHERE created_at >= ? AND created_at < ? AND created_at < ? ORDER BY created_at ASC",
            (*bounds, earliest_mac_te),
        ).fetchall()
    else:
        aa_rows = conn.execute(
            "SELECT created_at, app_name, category, duration_sec FROM app_activity WHERE created_at >= ? AND created_at < ? ORDER BY created_at ASC",
            bounds,
        ).fetchall()

    per_dev_intervals: Dict[str, List[Tuple[datetime.datetime, datetime.datetime]]] = {}
    per_dev_last_at: Dict[str, str] = {}
    per_dev_recent_app: Dict[str, Tuple[str, str, datetime.datetime]] = {}

    for r in aa_rows:
        end_dt = parse_ts_safe(str(r["created_at"] or ""))
        if end_dt is None:
            continue
        dur = max(1, int(r["duration_sec"] or 10))
        start_dt = end_dt - datetime.timedelta(seconds=dur)
        per_dev_intervals.setdefault("mac-local", []).append((start_dt, end_dt))
        ts_str = str(r["created_at"] or "")
        if ts_str > per_dev_last_at.get("mac-local", ""):
            per_dev_last_at["mac-local"] = ts_str
            per_dev_recent_app["mac-local"] = (str(r["app_name"] or ""), str(r["category"] or "neutral"), end_dt)

    for r in te_rows:
        dev_id = str(r["device_id"] or "mac-local")
        ev_type = str(r["event_type"] or "app_usage")
        bid = str(r["bundle_id"] or "")
        an = str(r["app_name"] or "")
        if dev_id.startswith("apple-") and is_ios_system_noise(bid, an):
            continue
        s_dt = parse_ts_safe(str(r["started_at"] or ""))
        e_dt = parse_ts_safe(str(r["ended_at"] or "")) or s_dt
        if s_dt is None or e_dt is None:
            continue
        if e_dt <= s_dt:
            dur = max(1, int(r["duration_sec"] or 1))
            e_dt = s_dt + datetime.timedelta(seconds=dur)
        end_s = e_dt.strftime("%Y-%m-%d %H:%M:%S")
        if end_s > per_dev_last_at.get(dev_id, ""):
            per_dev_last_at[dev_id] = end_s
        if ev_type not in ("idle", "screen_lock"):
            per_dev_intervals.setdefault(dev_id, []).append((s_dt, e_dt))
            prev = per_dev_recent_app.get(dev_id)
            if prev is None or e_dt >= prev[2]:
                per_dev_recent_app[dev_id] = (an, str(r["category"] or "neutral"), e_dt)

    recent_cutoff = now_dt_val - datetime.timedelta(minutes=15)
    out: List[Dict[str, Any]] = []
    for r in dev_rows:
        item = format_device_row(dict(r))
        dev_id = str(item["device_id"])
        active_secs = sum_intervals_sec(per_dev_intervals.get(dev_id, []))
        today_min = round(active_secs / 60, 1)
        last_act = per_dev_last_at.get(dev_id) or str(item.get("last_seen_at") or "")
        rec = per_dev_recent_app.get(dev_id)
        is_recent = False
        if dev_id == "mac-local":
            is_recent = not bool(app_state.current_host_context.get("screen_locked")) and str(
                app_state.current_mac_app.get("status") or ""
            ) != "idle"
            if app_state.current_mac_app.get("display_label") or app_state.current_mac_app.get("app_name"):
                item["recent_app"] = str(
                    app_state.current_mac_app.get("display_label") or app_state.current_mac_app.get("app_name") or ""
                )
                item["recent_category"] = str(app_state.current_mac_app.get("category") or "neutral")
            else:
                item["recent_app"] = rec[0] if rec else ""
                item["recent_category"] = rec[1] if rec else "neutral"
        else:
            item["recent_app"] = rec[0] if rec else ""
            item["recent_category"] = rec[1] if rec else "neutral"
            if rec is not None and rec[2] >= recent_cutoff:
                is_recent = True

        item["today_active_min"] = today_min
        item["active_today"] = today_min > 0
        item["last_activity_at"] = last_act
        item["is_recently_active"] = is_recent
        out.append(item)

    out.sort(key=lambda x: x.get("last_activity_at") or "", reverse=True)
    out.sort(
        key=lambda x: (
            1 if x["hidden"] else 0,
            0 if (x["active_today"] or x.get("status") in ("online", "active")) else 1,
            _DEVICE_TYPE_ORDER.get(str(x.get("effective_type") or "device"), 9),
        )
    )
    return out


def get_day_sleep_windows(conn: sqlite3.Connection, date_str: str) -> List[Dict[str, Any]]:
    now_val = now_dt()
    day_start = datetime.datetime.strptime(date_str, "%Y-%m-%d")
    day_end = now_val if date_str == now_val.strftime("%Y-%m-%d") else (day_start + datetime.timedelta(days=1))
    day_start_s = day_start.strftime("%Y-%m-%d %H:%M:%S")
    day_end_s = day_end.strftime("%Y-%m-%d %H:%M:%S")
    rows = conn.execute(
        """
        SELECT bed_at, wakeup_at, total_minutes, deep_minutes, light_minutes, rem_minutes, awake_minutes
        FROM sleep_sessions
        WHERE bed_at <= ? AND wakeup_at >= ?
        ORDER BY bed_ts ASC
        """,
        (day_end_s, day_start_s),
    ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        b_dt = parse_ts_safe(str(r["bed_at"] or ""))
        w_dt = parse_ts_safe(str(r["wakeup_at"] or ""))
        if b_dt is None or w_dt is None:
            continue
        cs = max(day_start, b_dt)
        ce = min(day_end, w_dt)
        if ce <= cs:
            continue
        dur_s = int((ce - cs).total_seconds())
        out.append(
            {
                "start_dt": cs,
                "end_dt": ce,
                "started_at": cs.strftime("%Y-%m-%d %H:%M:%S"),
                "ended_at": ce.strftime("%Y-%m-%d %H:%M:%S"),
                "duration_sec": dur_s,
                "duration_min": round(dur_s / 60, 1),
                "total_minutes": int(r["total_minutes"] or round(dur_s / 60)),
                "deep_minutes": int(r["deep_minutes"] or 0),
                "light_minutes": int(r["light_minutes"] or 0),
                "rem_minutes": int(r["rem_minutes"] or 0),
                "bed_at": str(r["bed_at"] or ""),
                "wakeup_at": str(r["wakeup_at"] or ""),
            }
        )
    return out


def analyze_timeline_segments(
    conn: sqlite3.Connection,
    date_str: str,
    raw_segments: List[Dict[str, Any]],
    filtered_short_count: int = 0,
) -> Dict[str, Any]:
    dev_map = load_device_map(conn)
    sleep_windows_raw = get_day_sleep_windows(conn, date_str)

    def _dev_meta(dev_id: str) -> Tuple[str, str]:
        d = dev_map.get(dev_id)
        if d:
            return str(d["display_name"]), str(d["effective_type"])
        if dev_id == "mac-local":
            return "Mac", "desktop"
        if dev_id.startswith("apple-"):
            return f"Apple 设备 · {dev_id.replace('apple-', '', 1)[:4].upper()}", "phone"
        return dev_id, "device"

    norm_segs: List[Dict[str, Any]] = []
    for s in raw_segments:
        s_dt = s.get("start_dt") or parse_ts_safe(str(s.get("started_at") or ""))
        e_dt = s.get("end_dt") or parse_ts_safe(str(s.get("ended_at") or ""))
        if s_dt is None or e_dt is None:
            continue
        if e_dt <= s_dt:
            dur_s = max(1, int(s.get("duration_sec") or 1))
            e_dt = s_dt + datetime.timedelta(seconds=dur_s)
        dur_sec = max(1, int(s.get("duration_sec") or int((e_dt - s_dt).total_seconds())))
        dev_id = str(s.get("primary_device") or "mac-local")
        d_name, d_type = _dev_meta(dev_id)
        meta = s.get("meta")
        if not isinstance(meta, dict):
            meta = {}
        norm_segs.append(
            {
                "date_str": date_str,
                "start_dt": s_dt,
                "end_dt": e_dt,
                "started_at": s_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "ended_at": e_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "duration_sec": dur_sec,
                "duration_min": round(dur_sec / 60, 1),
                "primary_device": dev_id,
                "device_name": d_name,
                "device_type": d_type,
                "state": str(s.get("state") or "neutral"),
                "title": str(s.get("title") or ""),
                "detail": str(s.get("detail") or ""),
                "location_label": str(s.get("location_label") or ""),
                "meta": meta,
            }
        )

    norm_segs.sort(key=lambda x: (x["start_dt"], x["end_dt"]))

    pts = sorted({p for seg in norm_segs for p in (seg["start_dt"], seg["end_dt"])})
    wall_state_secs: Dict[str, float] = {}
    wall_location_secs: Dict[str, float] = {}
    raw_concurrent_slices: List[Dict[str, Any]] = []
    concurrent_secs = 0.0

    for idx in range(len(pts) - 1):
        t0, t1 = pts[idx], pts[idx + 1]
        if t1 <= t0:
            continue
        covering = [seg for seg in norm_segs if seg["start_dt"] <= t0 and seg["end_dt"] >= t1]
        if not covering:
            continue
        dt_sec = (t1 - t0).total_seconds()
        win_state = max((seg["state"] for seg in covering), key=lambda st: _STATE_PRIORITY.get(st, 0))
        wall_state_secs[win_state] = wall_state_secs.get(win_state, 0.0) + dt_sec

        loc_val = next((seg["location_label"] for seg in covering if seg["location_label"]), "") or "未标记地点"
        wall_location_secs[loc_val] = wall_location_secs.get(loc_val, 0.0) + dt_sec

        active_covering = [seg for seg in covering if seg["state"] != "idle_or_away"]
        act_devs = tuple(sorted({seg["primary_device"] for seg in active_covering}))
        if len(act_devs) >= 2:
            concurrent_secs += dt_sec
            raw_concurrent_slices.append(
                {
                    "start_dt": t0,
                    "end_dt": t1,
                    "devices": act_devs,
                    "state": win_state,
                }
            )

    merged_cw: List[Dict[str, Any]] = []
    for sl in raw_concurrent_slices:
        if merged_cw:
            prev = merged_cw[-1]
            gap = (sl["start_dt"] - prev["end_dt"]).total_seconds()
            if gap <= 60 and prev["devices"] == sl["devices"]:
                prev["end_dt"] = sl["end_dt"]
                if _STATE_PRIORITY.get(sl["state"], 0) > _STATE_PRIORITY.get(prev["state"], 0):
                    prev["state"] = sl["state"]
                continue
        merged_cw.append(dict(sl))

    concurrent_windows: List[Dict[str, Any]] = []
    for cw in merged_cw:
        dur_s = int(round((cw["end_dt"] - cw["start_dt"]).total_seconds()))
        if dur_s <= 0:
            continue
        devs_info = []
        for did in cw["devices"]:
            dn, dt = _dev_meta(did)
            devs_info.append({"device_id": did, "display_name": dn, "device_type": dt})
        devs_info.sort(key=lambda x: _DEVICE_TYPE_ORDER.get(x["device_type"], 9))
        concurrent_windows.append(
            {
                "started_at": cw["start_dt"].strftime("%Y-%m-%d %H:%M:%S"),
                "ended_at": cw["end_dt"].strftime("%Y-%m-%d %H:%M:%S"),
                "duration_sec": dur_s,
                "duration_min": round(dur_s / 60, 1),
                "state": cw["state"],
                "devices": devs_info,
            }
        )

    focus_sec = wall_state_secs.get("focus", 0.0)
    distract_sec = wall_state_secs.get("distraction", 0.0)
    neutral_sec = wall_state_secs.get("neutral", 0.0)
    workout_sec = wall_state_secs.get("workout", 0.0)
    sleep_sec = wall_state_secs.get("sleep", 0.0)
    if sleep_sec == 0.0 and sleep_windows_raw:
        sleep_sec = sum_intervals_sec([(w["start_dt"], w["end_dt"]) for w in sleep_windows_raw])
    idle_sec = wall_state_secs.get("idle_or_away", 0.0)
    active_sec = focus_sec + distract_sec + neutral_sec + workout_sec
    total_tracked_sec = active_sec + idle_sec + sleep_sec

    wall_clock_summary = {
        "focus_min": round(focus_sec / 60, 1),
        "distraction_min": round(distract_sec / 60, 1),
        "neutral_min": round(neutral_sec / 60, 1),
        "workout_min": round(workout_sec / 60, 1),
        "sleep_min": round(sleep_sec / 60, 1),
        "idle_min": round(idle_sec / 60, 1),
        "active_min": round(active_sec / 60, 1),
        "total_tracked_min": round(total_tracked_sec / 60, 1),
        "concurrent_min": round(concurrent_secs / 60, 1),
        "concurrent_ratio_pct": round((concurrent_secs / active_sec) * 100, 1) if active_sec > 0 else 0.0,
        "focus_ratio_pct": round((focus_sec / (focus_sec + distract_sec)) * 100, 1) if (focus_sec + distract_sec) > 0 else None,
    }

    summary_by_state = {
        k: round(v / 60, 1)
        for k, v in wall_state_secs.items()
        if round(v / 60, 1) > 0
    }
    summary_by_location = {
        k: round(v / 60, 1)
        for k, v in wall_location_secs.items()
        if round(v / 60, 1) > 0
    }

    by_dev_segs: Dict[str, List[Dict[str, Any]]] = {}
    for seg in norm_segs:
        by_dev_segs.setdefault(seg["primary_device"], []).append(seg)

    device_summaries: List[Dict[str, Any]] = []
    device_tracks: List[Dict[str, Any]] = []
    summary_by_device: Dict[str, float] = {}

    def _to_public_seg(s: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "date_str": s["date_str"],
            "started_at": s["started_at"],
            "ended_at": s["ended_at"],
            "duration_sec": s["duration_sec"],
            "duration_min": s["duration_min"],
            "primary_device": s["primary_device"],
            "device_name": s["device_name"],
            "device_type": s["device_type"],
            "state": s["state"],
            "title": s["title"],
            "detail": s["detail"],
            "location_label": s["location_label"],
            "meta": s["meta"],
        }

    for dev_id, segs in by_dev_segs.items():
        d_name, d_type = _dev_meta(dev_id)
        active_iv = [(s["start_dt"], s["end_dt"]) for s in segs if s["state"] != "idle_or_away"]
        idle_iv = [(s["start_dt"], s["end_dt"]) for s in segs if s["state"] == "idle_or_away"]
        act_min = round(sum_intervals_sec(active_iv) / 60, 1)
        idl_min = round(sum_intervals_sec(idle_iv) / 60, 1)
        f_min = round(sum_intervals_sec([(s["start_dt"], s["end_dt"]) for s in segs if s["state"] == "focus"]) / 60, 1)
        d_min = round(sum_intervals_sec([(s["start_dt"], s["end_dt"]) for s in segs if s["state"] == "distraction"]) / 60, 1)
        n_min = round(sum_intervals_sec([(s["start_dt"], s["end_dt"]) for s in segs if s["state"] == "neutral"]) / 60, 1)

        summary_by_device[dev_id] = act_min if act_min > 0 else idl_min
        device_summaries.append(
            {
                "device_id": dev_id,
                "display_name": d_name,
                "device_type": d_type,
                "active_minutes": act_min,
                "idle_minutes": idl_min,
                "focus_minutes": f_min,
                "distraction_minutes": d_min,
                "neutral_minutes": n_min,
                "segment_count": len(segs),
            }
        )
        device_tracks.append(
            {
                "device_id": dev_id,
                "display_name": d_name,
                "device_type": d_type,
                "active_minutes": act_min,
                "idle_minutes": idl_min,
                "segments": [
                    {
                        "started_at": s["started_at"],
                        "ended_at": s["ended_at"],
                        "duration_sec": s["duration_sec"],
                        "duration_min": s["duration_min"],
                        "primary_device": s["primary_device"],
                        "device_name": s["device_name"],
                        "device_type": s["device_type"],
                        "state": s["state"],
                        "title": s["title"],
                        "detail": s["detail"],
                        "location_label": s["location_label"],
                        "meta": s["meta"],
                    }
                    for s in segs
                ],
            }
        )

    device_summaries.sort(key=lambda x: (_DEVICE_TYPE_ORDER.get(x["device_type"], 9), -x["active_minutes"]))
    device_tracks.sort(key=lambda x: (_DEVICE_TYPE_ORDER.get(x["device_type"], 9), -x["active_minutes"]))

    active_segs = sorted((s for s in norm_segs if s["state"] != "idle_or_away"), key=lambda x: (x["start_dt"], x["end_dt"]))
    idle_segs = [s for s in norm_segs if s["state"] == "idle_or_away"]

    def _single_cluster(s: Dict[str, Any]) -> Dict[str, Any]:
        pub = _to_public_seg(s)
        return {
            "is_concurrent": False,
            "started_at": s["started_at"],
            "ended_at": s["ended_at"],
            "duration_sec": s["duration_sec"],
            "duration_min": s["duration_min"],
            "overlap_min": 0.0,
            "state": s["state"],
            "primary_device": s["primary_device"],
            "device_name": s["device_name"],
            "device_type": s["device_type"],
            "title": s["title"],
            "location_label": s["location_label"],
            "devices": [{"device_id": s["primary_device"], "display_name": s["device_name"], "device_type": s["device_type"]}],
            "meta": s["meta"],
            "items": [pub],
        }

    groups: List[List[Dict[str, Any]]] = []
    cur_group: List[Dict[str, Any]] = []
    cur_end: Optional[datetime.datetime] = None
    for seg in active_segs:
        if cur_group and cur_end is not None and seg["start_dt"] < cur_end:
            cur_group.append(seg)
            if seg["end_dt"] > cur_end:
                cur_end = seg["end_dt"]
        else:
            if cur_group:
                groups.append(cur_group)
            cur_group = [seg]
            cur_end = seg["end_dt"]
    if cur_group:
        groups.append(cur_group)

    merged_clusters: List[Dict[str, Any]] = []
    for grp in groups:
        distinct_devs = sorted({x["primary_device"] for x in grp})
        overlap_sec = 0.0
        if len(distinct_devs) >= 2:
            g_pts = sorted({p for x in grp for p in (x["start_dt"], x["end_dt"])})
            for gi in range(len(g_pts) - 1):
                gt0, gt1 = g_pts[gi], g_pts[gi + 1]
                if gt1 <= gt0:
                    continue
                g_devs = {x["primary_device"] for x in grp if x["start_dt"] <= gt0 and x["end_dt"] >= gt1}
                if len(g_devs) >= 2:
                    overlap_sec += (gt1 - gt0).total_seconds()

        if len(distinct_devs) >= 2 and overlap_sec > 0:
            c_start = min(x["start_dt"] for x in grp)
            c_end = max(x["end_dt"] for x in grp)
            c_dur = max(1, int(round((c_end - c_start).total_seconds())))
            c_state = max((x["state"] for x in grp), key=lambda st: _STATE_PRIORITY.get(st, 0))
            c_loc = next((x["location_label"] for x in grp if x["location_label"]), "")
            hrs = [x["meta"]["avg_hr"] for x in grp if isinstance(x.get("meta"), dict) and x["meta"].get("avg_hr")]
            devs_info = []
            for did in distinct_devs:
                dn, dt = _dev_meta(did)
                devs_info.append({"device_id": did, "display_name": dn, "device_type": dt})
            devs_info.sort(key=lambda x: _DEVICE_TYPE_ORDER.get(x["device_type"], 9))
            grp_sorted = sorted(grp, key=lambda x: (x["start_dt"], _DEVICE_TYPE_ORDER.get(x["device_type"], 9)))
            merged_clusters.append(
                {
                    "is_concurrent": True,
                    "started_at": c_start.strftime("%Y-%m-%d %H:%M:%S"),
                    "ended_at": c_end.strftime("%Y-%m-%d %H:%M:%S"),
                    "duration_sec": c_dur,
                    "duration_min": round(c_dur / 60, 1),
                    "overlap_min": round(overlap_sec / 60, 1),
                    "state": c_state,
                    "primary_device": "multi",
                    "device_name": " + ".join(d["display_name"] for d in devs_info),
                    "device_type": "multi",
                    "title": " · ".join(dict.fromkeys(x["title"] for x in grp_sorted if x["title"])),
                    "location_label": c_loc,
                    "devices": devs_info,
                    "meta": {"avg_hr": round(sum(hrs) / len(hrs))} if hrs else {},
                    "items": [_to_public_seg(x) for x in grp_sorted],
                }
            )
        else:
            for x in grp:
                merged_clusters.append(_single_cluster(x))

    for x in idle_segs:
        merged_clusters.append(_single_cluster(x))

    merged_clusters.sort(key=lambda c: (c["started_at"], c["ended_at"]))

    out_segments = [_to_public_seg(s) for s in norm_segs]
    public_sleep_windows = [
        {k: v for k, v in w.items() if k not in ("start_dt", "end_dt")}
        for w in sleep_windows_raw
    ]
    return {
        "date": date_str,
        "segment_count": len(out_segments),
        "segments": out_segments,
        "summary_by_state": summary_by_state,
        "summary_by_device": summary_by_device,
        "summary_by_location": summary_by_location,
        "wall_clock_summary": wall_clock_summary,
        "device_summaries": device_summaries,
        "device_tracks": device_tracks,
        "concurrent_windows": concurrent_windows,
        "sleep_windows": public_sleep_windows,
        "merged_clusters": merged_clusters,
        "filtered_short_count": filtered_short_count,
    }


def rebuild_daily_timeline(conn: sqlite3.Connection, date_str: str) -> Dict[str, Any]:
    bounds = day_bounds(date_str)
    cached = cached_segments(conn, date_str)
    if cached is not None:
        rows, filtered = cached
        return analyze_timeline_segments(conn, date_str, rows, filtered_short_count=filtered)
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    now_val = now_dt()
    day_start = datetime.datetime.strptime(date_str, "%Y-%m-%d")
    day_end = now_val if date_str == now_val.strftime("%Y-%m-%d") else (day_start + datetime.timedelta(days=1))

    dev_map = load_device_map(conn)
    hidden_devs = {did for did, d in dev_map.items() if d.get("hidden")}

    te_rows = conn.execute(
        """
        SELECT * FROM telemetry_events
        WHERE started_at >= ? AND started_at < ? AND event_type != 'health'
        ORDER BY started_at ASC, id ASC
        """,
        bounds,
    ).fetchall()

    earliest_te_ts: Optional[str] = None
    for r in te_rows:
        if str(r["device_id"] or "") == "mac-local" and r["event_type"] in ("app_usage", "idle", "screen_lock"):
            earliest_te_ts = r["started_at"]
            break

    if earliest_te_ts:
        aa_rows = conn.execute(
            "SELECT * FROM app_activity WHERE created_at >= ? AND created_at < ? AND created_at < ? ORDER BY created_at ASC, id ASC",
            (*bounds, earliest_te_ts),
        ).fetchall()
    else:
        aa_rows = conn.execute(
            "SELECT * FROM app_activity WHERE created_at >= ? AND created_at < ? ORDER BY created_at ASC, id ASC",
            bounds,
        ).fetchall()

    raw_items: List[Dict[str, Any]] = []
    if "mac-local" not in hidden_devs:
        for r in aa_rows:
            end_dt = parse_ts_safe(r["created_at"])
            if end_dt is None:
                continue
            dur = max(1, int(r["duration_sec"] or 10))
            start_dt = max(day_start, end_dt - datetime.timedelta(seconds=dur))
            end_dt = min(day_end, end_dt)
            if end_dt <= start_dt:
                continue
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
                    "duration_sec": max(1, int((end_dt - start_dt).total_seconds())),
                }
            )

    for r in te_rows:
        dev_id = str(r["device_id"] or "mac-local")
        if dev_id in hidden_devs:
            continue
        bid = str(r["bundle_id"] or "")
        an = str(r["app_name"] or "")
        if dev_id.startswith("apple-") and is_ios_system_noise(bid, an):
            continue
        s_dt = parse_ts_safe(r["started_at"])
        e_dt = parse_ts_safe(r["ended_at"]) or s_dt
        if s_dt is None or e_dt is None:
            continue
        if e_dt <= s_dt:
            dur_fallback = max(1, int(r["duration_sec"] or 1))
            e_dt = s_dt + datetime.timedelta(seconds=dur_fallback)
        s_dt = max(day_start, s_dt)
        e_dt = min(day_end, e_dt)
        if e_dt <= s_dt:
            continue
        ev_type = str(r["event_type"] or "app_usage")
        if ev_type in ("idle", "screen_lock"):
            state = "idle_or_away"
            title = "已锁屏" if ev_type == "screen_lock" else "电脑空闲"
        else:
            state = str(r["category"] or ev_type or "neutral")
            title = an or ev_type
        dur = max(1, int(r["duration_sec"] or int((e_dt - s_dt).total_seconds())))
        dur = min(dur, max(1, int((e_dt - s_dt).total_seconds())))
        raw_items.append(
            {
                "device_id": dev_id,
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

    by_device: Dict[str, List[Dict[str, Any]]] = {}
    for it in raw_items:
        by_device.setdefault(it["device_id"], []).append(it)

    merged_per_device: List[Dict[str, Any]] = []
    for dev_id, items in by_device.items():
        items.sort(key=lambda x: (x["start_dt"], x["end_dt"]))
        dev_segs: List[Dict[str, Any]] = []
        for it in items:
            if dev_segs:
                prev = dev_segs[-1]
                gap = (it["start_dt"] - prev["end_dt"]).total_seconds()
                max_gap = 180 if it["state"] == "idle_or_away" else 120
                if dev_id == "mac-local":
                    # Ten-second samples may drift slightly. Never bridge a missed poll.
                    max_gap = 2
                if (
                    prev["state"] == it["state"]
                    and prev["title"] == it["title"]
                    and prev["location_label"] == it["location_label"]
                    and gap <= max_gap
                ):
                    if it["end_dt"] > prev["end_dt"]:
                        prev["end_dt"] = it["end_dt"]
                    prev["duration_sec"] = int((prev["end_dt"] - prev["start_dt"]).total_seconds())
                    if it["detail"] and not prev["detail"]:
                        prev["detail"] = it["detail"]
                    continue
            dev_segs.append(
                {
                    "date_str": date_str,
                    "start_dt": it["start_dt"],
                    "end_dt": it["end_dt"],
                    "duration_sec": max(1, it["duration_sec"]),
                    "primary_device": dev_id,
                    "state": it["state"],
                    "title": it["title"],
                    "detail": it["detail"],
                    "location_label": it["location_label"],
                    "confidence": 1.0,
                }
            )
        merged_per_device.extend(dev_segs)

    sleep_windows_raw = get_day_sleep_windows(conn, date_str)
    sleep_intervals = [(w["start_dt"], w["end_dt"]) for w in sleep_windows_raw]
    non_mac_active_union = merge_intervals(
        [
            (seg["start_dt"], seg["end_dt"])
            for seg in merged_per_device
            if seg["primary_device"] != "mac-local" and seg["state"] != "idle_or_away"
        ]
        + sleep_intervals
    )

    clipped_segments: List[Dict[str, Any]] = []
    filtered_short_count = 0
    for seg in merged_per_device:
        if seg["primary_device"] == "mac-local" and seg["state"] == "idle_or_away" and non_mac_active_union:
            pieces = subtract_intervals((seg["start_dt"], seg["end_dt"]), non_mac_active_union)
            for ps, pe in pieces:
                dur_s = int((pe - ps).total_seconds())
                if dur_s < 15:
                    filtered_short_count += 1
                    continue
                sub = dict(seg)
                sub["start_dt"] = ps
                sub["end_dt"] = pe
                sub["duration_sec"] = dur_s
                clipped_segments.append(sub)
        else:
            dur_s = max(int(seg["duration_sec"]), int((seg["end_dt"] - seg["start_dt"]).total_seconds()))
            # Keep even a single foreground sample. Short idle fragments are noise.
            minimum = 1 if seg["primary_device"] == "mac-local" and seg["state"] != "idle_or_away" else 15
            if dur_s < minimum:
                filtered_short_count += 1
                continue
            seg["duration_sec"] = dur_s
            clipped_segments.append(seg)

    clipped_segments.sort(key=lambda x: (x["start_dt"], x["end_dt"]))

    snaps = conn.execute(
        "SELECT created_at, steps, heart_rate_bpm, battery_percent FROM health_snapshots WHERE created_at >= ? AND created_at < ? ORDER BY created_at ASC",
        bounds,
    ).fetchall()
    parsed_snaps = [(dt, dict(s)) for s in snaps if (dt := parse_ts_safe(s["created_at"])) is not None]

    focus_rows = conn.execute(
        "SELECT title, started_at, ends_at FROM focus_sessions WHERE (started_at >= ? AND started_at < ?) OR (ends_at >= ? AND ends_at < ?)",
        bounds + bounds,
    ).fetchall()
    parsed_focus = [
        (s_dt, e_dt, str(f["title"] or ""))
        for f in focus_rows
        if (s_dt := parse_ts_safe(f["started_at"])) is not None and (e_dt := parse_ts_safe(f["ends_at"])) is not None
    ]

    persisted_segs: List[Dict[str, Any]] = []
    for seg in clipped_segments:
        s_str = seg["start_dt"].strftime("%Y-%m-%d %H:%M:%S")
        e_str = seg["end_dt"].strftime("%Y-%m-%d %H:%M:%S")
        dur = int(seg["duration_sec"])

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

        persisted_segs.append(
            {
                "date_str": date_str,
                "start_dt": seg["start_dt"],
                "end_dt": seg["end_dt"],
                "started_at": s_str,
                "ended_at": e_str,
                "duration_sec": dur,
                "primary_device": seg["primary_device"],
                "state": seg["state"],
                "title": seg["title"],
                "detail": seg["detail"],
                "location_label": seg["location_label"],
                "meta": meta,
            }
        )
    save_segments(conn, date_str, persisted_segs, filtered_short_count)
    conn.commit()
    return analyze_timeline_segments(conn, date_str, persisted_segs, filtered_short_count=filtered_short_count)


def build_current_context(conn: sqlite3.Connection) -> Dict[str, Any]:
    now_val = now_dt()
    today_prefix = now_val.strftime("%Y-%m-%d")
    cfg = db.get_monitor_config(conn)
    idle_threshold = max(30, int(cfg.get("mac_idle_threshold_sec", 180)))
    net = app_state.current_host_context.get("network") or {}
    router_mac = normalize_mac(str(net.get("router_mac") or ""))
    location_label = resolve_place_label(conn, router_mac) if router_mac else ""
    presence = compute_presence(app_state.current_host_context, band_manager.connected, idle_threshold)

    snap = conn.execute("SELECT * FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    snap_d = dict(snap) if snap else {}
    health_ov = get_health_overview(conn, days=7, limit=40)
    h_latest = health_ov.get("latest") or {}
    cached_stats = (app_state.cached_sync_state or {}).get("stats") or {}
    cached_bat = (app_state.cached_sync_state or {}).get("battery") or {}

    active_focus = conn.execute(
        "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
    ).fetchone()

    devices_out = enrich_devices_list(conn, today_prefix=today_prefix, now_dt_val=now_val)

    recent_mobile_devs = [
        d for d in devices_out
        if not d["hidden"]
        and d["device_id"] != "mac-local"
        and d.get("effective_type") != "wearable"
        and d.get("is_recently_active")
    ]
    active_device_ids = [
        d["device_id"] for d in devices_out
        if not d["hidden"] and d.get("effective_type") != "wearable" and d.get("is_recently_active")
    ]
    if presence.get("state") == "at_desk" and recent_mobile_devs:
        names = " / ".join(d["display_name"] for d in recent_mobile_devs[:2])
        presence = {
            **presence,
            "state": "multi_device_active",
            "label": f"多端并行（Mac + {names}）",
            "active_devices": active_device_ids,
        }
    elif presence.get("state") != "at_desk" and recent_mobile_devs:
        names = " / ".join(d["display_name"] for d in recent_mobile_devs[:2])
        presence = {
            **presence,
            "state": "mobile_active",
            "label": f"{names} 活跃（Mac 空闲）",
            "active_devices": active_device_ids,
        }
    else:
        presence = {**presence, "active_devices": active_device_ids}

    aa_rows = conn.execute(
        "SELECT category, SUM(duration_sec) AS secs FROM mac_activity_history WHERE created_at >= ? AND created_at < ? GROUP BY category",
        day_bounds(today_prefix),
    ).fetchall()
    aa_map = {r["category"]: int(r["secs"] or 0) for r in aa_rows}
    idle_row = conn.execute(
        "SELECT SUM(duration_sec) AS secs FROM telemetry_events WHERE started_at >= ? AND started_at < ? AND event_type IN ('idle', 'screen_lock')",
        day_bounds(today_prefix),
    ).fetchone()
    idle_secs = int((idle_row["secs"] if idle_row else 0) or 0)

    return {
        "local_time": now_str(),
        "presence": presence,
        "location_label": location_label,
        "router_mac": router_mac,
        "mac": {
            "app_name": app_state.current_mac_app.get("app_name", ""),
            "bundle_id": app_state.current_mac_app.get("bundle_id", ""),
            "display_label": app_state.current_mac_app.get("display_label", ""),
            "tab_title": app_state.current_mac_app.get("tab_title", ""),
            "tab_url": app_state.current_mac_app.get("tab_url", ""),
            "category": app_state.current_mac_app.get("category", "neutral"),
            "status": app_state.current_mac_app.get("status", "active"),
            "idle_sec": float(app_state.current_host_context.get("idle_sec") or 0.0),
            "screen_locked": bool(app_state.current_host_context.get("screen_locked")),
            "power": app_state.current_host_context.get("power") or {},
            "network": net,
            "hostname": app_state.current_host_context.get("hostname", ""),
            "model": app_state.current_host_context.get("model", ""),
            "updated_at": app_state.current_host_context.get("updated_at") or app_state.current_mac_app.get("updated_at", ""),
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
        "active_focus": format_focus_session(active_focus),
        "focus_mode": app_state.cached_apple_shared.get("focus_mode"),
        "apple_shared_ready": {
            "fda_granted": bool(app_state.cached_apple_shared.get("fda_granted")),
            "readable": app_state.cached_apple_shared.get("readable") or {},
        },
        "devices": devices_out,
        "today_totals": {
            "focus_minutes": round(aa_map.get("focus", 0) / 60, 1),
            "distraction_minutes": round(aa_map.get("distraction", 0) / 60, 1),
            "neutral_minutes": round(aa_map.get("neutral", 0) / 60, 1),
            "idle_minutes": round(idle_secs / 60, 1),
        },
    }
