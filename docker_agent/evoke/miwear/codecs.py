from __future__ import annotations

import datetime
import hashlib
import io
import json
import secrets
import zipfile
import zlib
from typing import Any, Dict, List, Optional, Tuple

from evoke.miwear.constants import (
    CLOCK_MODE_TO_INT,
    INT_TO_CLOCK_MODE,
    INT_TO_REMINDER_MODE,
    MEDIA_KEY_NAMES,
    REMINDER_MODE_TO_INT,
    WMO_TO_XIAOMI_WEATHER,
)
from evoke.miwear.protobuf import PBWriter, parse_pb, pb_all_bytes, pb_first_bytes, pb_first_int


def encode_time_pb(hour: int, minute: int) -> PBWriter:
    t = PBWriter()
    t.varint(1, max(0, min(23, int(hour))))
    t.varint(2, max(0, min(59, int(minute))))
    return t


def decode_time_pb(raw: Optional[bytes]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    pb = parse_pb(raw)
    h = pb_first_int(pb, 1) or 0
    m = pb_first_int(pb, 2) or 0
    return {"hour": h, "minute": m, "text": f"{h:02d}:{m:02d}"}


def encode_clock_data_pb(
    hour: int, minute: int, label: str, mode: str = "everyday", week_days: int = 0, enabled: bool = True
) -> PBWriter:
    mode_val = CLOCK_MODE_TO_INT.get(mode, 1)
    d = PBWriter()
    d.message(2, encode_time_pb(hour, minute))
    d.varint(3, mode_val)
    if mode_val == 5 or week_days > 0:
        d.varint(4, week_days)
    d.bool(5, enabled)
    d.string(6, label or "闹钟")
    return d


def decode_clock_info_pb(raw: bytes) -> Dict[str, Any]:
    pb = parse_pb(raw)
    alarm_id = pb_first_int(pb, 1) or 0
    data_pb = parse_pb(pb_first_bytes(pb, 2) or b"")
    t = decode_time_pb(pb_first_bytes(data_pb, 2)) or {"hour": 0, "minute": 0, "text": "00:00"}
    mode_int = pb_first_int(data_pb, 3)
    mode_int = 1 if mode_int is None else mode_int
    week_days = pb_first_int(data_pb, 4) or 0
    enabled = bool(pb_first_int(data_pb, 5))
    label = (pb_first_bytes(data_pb, 6) or b"").decode("utf-8", "replace")
    return {
        "id": alarm_id,
        "hour": t["hour"],
        "minute": t["minute"],
        "time": t["text"],
        "mode": INT_TO_CLOCK_MODE.get(mode_int, f"mode_{mode_int}"),
        "week_days": week_days,
        "enabled": enabled,
        "label": label,
    }


def encode_sedentary_pb(
    on: bool,
    start_hour: int,
    start_minute: int,
    end_hour: int,
    end_minute: int,
    no_disturb_lunch: bool = True,
    lunch_start_hour: int = 12,
    lunch_start_minute: int = 0,
    lunch_end_hour: int = 14,
    lunch_end_minute: int = 0,
    stretch_guide: Optional[int] = None,
) -> PBWriter:
    s = PBWriter()
    s.bool(1, on)
    s.message(2, encode_time_pb(start_hour, start_minute))
    s.message(3, encode_time_pb(end_hour, end_minute))
    s.bool(4, no_disturb_lunch)
    if stretch_guide is not None and stretch_guide in (0, 1, 2):
        s.varint(5, stretch_guide)
    s.message(6, encode_time_pb(lunch_start_hour, lunch_start_minute))
    s.message(7, encode_time_pb(lunch_end_hour, lunch_end_minute))
    return s


def decode_sedentary_pb(raw: bytes) -> Dict[str, Any]:
    pb = parse_pb(raw)
    start_t = decode_time_pb(pb_first_bytes(pb, 2)) or {"hour": 9, "minute": 0, "text": "09:00"}
    end_t = decode_time_pb(pb_first_bytes(pb, 3)) or {"hour": 18, "minute": 0, "text": "18:00"}
    lunch_start = decode_time_pb(pb_first_bytes(pb, 6)) or {"hour": 12, "minute": 0, "text": "12:00"}
    lunch_end = decode_time_pb(pb_first_bytes(pb, 7)) or {"hour": 14, "minute": 0, "text": "14:00"}
    stretch = pb_first_int(pb, 5)
    return {
        "on": bool(pb_first_int(pb, 1)),
        "start_time": start_t["text"],
        "end_time": end_t["text"],
        "no_disturb_lunch": bool(pb_first_int(pb, 4)),
        "lunch_start": lunch_start["text"],
        "lunch_end": lunch_end["text"],
        "stretch_guide": stretch,
    }


def encode_date_pb(year: int, month: int, day: int) -> PBWriter:
    d = PBWriter()
    d.varint(1, int(year))
    d.varint(2, max(1, min(12, int(month))))
    d.varint(3, max(1, min(31, int(day))))
    return d


def decode_date_pb(raw: Optional[bytes]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    pb = parse_pb(raw)
    y = pb_first_int(pb, 1) or 1970
    m = pb_first_int(pb, 2) or 1
    d = pb_first_int(pb, 3) or 1
    return {"year": y, "month": m, "day": d, "text": f"{y:04d}-{m:02d}-{d:02d}"}


def encode_full_time_pb(hour: int, minute: int, second: int = 0) -> PBWriter:
    t = PBWriter()
    t.varint(1, max(0, min(23, int(hour))))
    t.varint(2, max(0, min(59, int(minute))))
    t.varint(3, max(0, min(59, int(second))))
    return t


def decode_full_time_pb(raw: Optional[bytes]) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    pb = parse_pb(raw)
    h = pb_first_int(pb, 1) or 0
    m = pb_first_int(pb, 2) or 0
    s = pb_first_int(pb, 3) or 0
    return {"hour": h, "minute": m, "second": s, "text": f"{h:02d}:{m:02d}"}


def encode_reminder_details_pb(
    date_str: str,
    time_str: str,
    title: str,
    repeat_mode: str = "once",
    repeat_flags: Optional[int] = None,
) -> PBWriter:
    d_parts = [int(x) for x in date_str.strip().split("-")]
    if len(d_parts) != 3:
        raise ValueError(f"Invalid date format (expected YYYY-MM-DD): {date_str}")
    y, mo, dy = d_parts
    dt = datetime.date(y, mo, dy)

    t_parts = [int(x) for x in time_str.strip().split(":")]
    if len(t_parts) < 2:
        raise ValueError(f"Invalid time format (expected HH:MM): {time_str}")
    hh, mm = t_parts[0], t_parts[1]
    ss = t_parts[2] if len(t_parts) >= 3 else 0

    mode_val = REMINDER_MODE_TO_INT.get(repeat_mode, 0)
    if repeat_flags is None:
        flags_val = dt.isoweekday() if mode_val == 5 else 64
    else:
        flags_val = int(repeat_flags)

    w = PBWriter()
    w.message(1, encode_date_pb(y, mo, dy))
    w.message(2, encode_full_time_pb(hh, mm, ss))
    w.varint(3, mode_val)
    w.varint(4, flags_val)
    w.string(5, title or "日程提醒")
    return w


def decode_reminder_info_pb(raw: bytes) -> Dict[str, Any]:
    pb = parse_pb(raw)
    rem_id = pb_first_int(pb, 1) or 0
    det = parse_pb(pb_first_bytes(pb, 2) or b"")
    d_obj = decode_date_pb(pb_first_bytes(det, 1)) or {"year": 2026, "month": 1, "day": 1, "text": "2026-01-01"}
    t_obj = decode_full_time_pb(pb_first_bytes(det, 2)) or {"hour": 9, "minute": 0, "second": 0, "text": "09:00"}
    mode_int = pb_first_int(det, 3)
    mode_int = 0 if mode_int is None else mode_int
    repeat_flags = pb_first_int(det, 4)
    if repeat_flags is None:
        repeat_flags = 64
    title = (pb_first_bytes(det, 5) or b"").decode("utf-8", "replace")
    return {
        "id": rem_id,
        "date": d_obj["text"],
        "time": t_obj["text"],
        "datetime": f"{d_obj['text']} {t_obj['text']}",
        "mode": INT_TO_REMINDER_MODE.get(mode_int, f"mode_{mode_int}"),
        "repeat_flags": repeat_flags,
        "title": title,
    }


def encode_notification_pb(
    title: str,
    message: str,
    app_name: str = "Person Evoke",
    uid: Optional[int] = None,
    now_str: Optional[str] = None,
    package: str = "com.xiaomi.evoke",
) -> Tuple[int, PBWriter]:
    if uid is None:
        uid = int.from_bytes(secrets.token_bytes(4), "big") & 0x7FFFFFFF
    if now_str is None:
        now_str = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
    pkg = package or "com.xiaomi.evoke"
    data = PBWriter()
    data.string(1, pkg)
    data.string(2, app_name or "Person Evoke")
    data.string(3, title or "Person Evoke")
    data.string(4, "")
    data.string(5, message or "")
    data.string(6, now_str)
    data.varint(7, uid)
    data.string(12, f"0|{pkg}|{uid}|null|1000")
    data.bool(13, True)

    notif2 = PBWriter()
    notif2.message(1, data)

    notif = PBWriter()
    notif.message(3, notif2)
    return uid, notif


def encode_calendar_sync_pb(events: List[Dict[str, Any]], disabled: bool = False) -> PBWriter:
    cal_list = PBWriter()
    if disabled:
        cal_list.bool(2, True)
    else:
        for ev in events[:50]:
            item = PBWriter()
            item.string(1, str(ev.get("title") or "日程"))
            item.string(2, str(ev.get("description") or ""))
            item.string(3, str(ev.get("location") or ""))
            item.varint(4, max(0, int(ev.get("start", 0))))
            item.varint(5, max(0, int(ev.get("end", 0))))
            item.bool(6, bool(ev.get("all_day", False)))
            item.varint(7, max(0, int(ev.get("notify_minutes_before", 0))))
            cal_list.message(1, item)
    cal = PBWriter()
    cal.message(2, cal_list)
    return cal


def wmo_to_xiaomi_condition(wmo_code: Optional[int]) -> int:
    if wmo_code is None:
        return 1
    return WMO_TO_XIAOMI_WEATHER.get(int(wmo_code), 1)


def _iso_ts_with_colon(dt: Optional[datetime.datetime] = None) -> str:
    cur = dt or datetime.datetime.now().astimezone()
    if cur.tzinfo is None:
        cur = cur.astimezone()
    s = cur.strftime("%Y-%m-%dT%H:%M:%S%z")
    if len(s) >= 5 and s[-5] in ("+", "-") and ":" not in s[-5:]:
        s = s[:-2] + ":" + s[-2:]
    return s


def _weather_location_key(city: str) -> str:
    return f"accu:{zlib.crc32((city or 'Beijing').encode('utf-8')) % 1000000}"


def encode_weather_unit_pb(value: int, unit: str) -> PBWriter:
    w = PBWriter()
    w.string(1, unit)
    w.sint32(2, int(value))
    return w


def encode_weather_metadata_pb(city: str, pub_ts: Optional[str] = None, is_current: bool = True) -> PBWriter:
    ts = pub_ts or _iso_ts_with_colon()
    city_name = (city or "Beijing").strip()
    w = PBWriter()
    w.string(1, ts)
    w.string(2, "")
    w.string(3, city_name)
    w.string(4, _weather_location_key(city_name))
    w.bool(5, is_current)
    return w


def encode_weather_current_pb(
    city: str,
    temp_c: int,
    condition_code: int,
    humidity: int = 50,
    wind_level: int = 2,
    wind_dir: str = "0",
    pressure_hpa: float = 1013.0,
    uv: int = 0,
    aqi: int = 35,
    pub_ts: Optional[str] = None,
) -> PBWriter:
    cond = max(0, min(33, int(condition_code)))
    cur = PBWriter()
    cur.message(1, encode_weather_metadata_pb(city, pub_ts=pub_ts, is_current=True))
    cur.varint(2, cond)
    cur.message(3, encode_weather_unit_pb(int(round(temp_c)), "℃"))
    cur.message(4, encode_weather_unit_pb(int(round(humidity)), "%"))
    cur.message(5, encode_weather_unit_pb(int(wind_level), str(wind_dir)))
    cur.message(6, encode_weather_unit_pb(int(uv), ""))
    cur.message(7, encode_weather_unit_pb(int(aqi), "良" if int(aqi) <= 100 else "轻度"))
    cur.message(8, PBWriter())
    cur.float32(9, float(pressure_hpa) * 100.0)
    wrap = PBWriter()
    wrap.message(1, cur)
    return wrap


def encode_weather_forecast_pb(
    city: str,
    daily_list: List[Dict[str, Any]],
    pub_ts: Optional[str] = None,
) -> PBWriter:
    entries = PBWriter()
    for day in daily_list[:7]:
        cond = max(0, min(33, int(day.get("condition_code", 1))))
        max_t = int(round(float(day.get("max_temp", 20))))
        min_t = int(round(float(day.get("min_temp", 10))))

        aqi_w = encode_weather_unit_pb(int(day.get("aqi", 35)), "良")
        cond_r = PBWriter()
        cond_r.sint32(1, cond)
        cond_r.sint32(2, cond)
        temp_r = PBWriter()
        temp_r.sint32(1, max_t)
        temp_r.sint32(2, min_t)

        sr_ss = PBWriter()
        sr_ss.string(1, str(day.get("sunrise") or ""))
        sr_ss.string(2, str(day.get("sunset") or ""))

        fe = PBWriter()
        fe.message(1, aqi_w)
        fe.message(2, cond_r)
        fe.message(3, temp_r)
        fe.string(4, "℃")
        fe.message(5, sr_ss)
        entries.message(1, fe)

    wf = PBWriter()
    wf.message(1, encode_weather_metadata_pb(city, pub_ts=pub_ts, is_current=True))
    wf.message(2, entries)

    wrap = PBWriter()
    wrap.message(2, wf)
    return wrap


def encode_music_info_pb(
    state: int,
    track: str,
    artist: str = "",
    volume: int = 80,
    position: int = 0,
    duration: int = 0,
) -> PBWriter:
    st = int(state)
    dur = int(duration)
    if st in (1, 2) and dur <= 0:
        dur = 1800
    info = PBWriter()
    info.varint(1, st)
    info.varint(2, max(0, min(100, int(volume))))
    info.string(4, track or "Person Evoke")
    if artist:
        info.string(5, artist)
    info.varint(6, max(0, int(position)))
    info.varint(7, max(0, dur))
    music = PBWriter()
    music.message(1, info)
    return music


def decode_band_event(ptype: int, pid: int, pkt: Dict[int, List[Any]]) -> Optional[Dict[str, Any]]:
    if ptype == 18 and pid == 2:
        music_pb = parse_pb(pb_first_bytes(pkt, 20) or b"")
        key_pb = parse_pb(pb_first_bytes(music_pb, 2) or b"")
        k = pb_first_int(key_pb, 1)
        vol = pb_first_int(key_pb, 2)
        return {
            "type": "media_key",
            "key": MEDIA_KEY_NAMES.get(k if k is not None else -1, f"key_{k}"),
            "raw_key": k,
            "volume": vol,
        }
    if ptype == 18 and pid == 0:
        return {"type": "music_get"}
    if ptype == 7 and pid == 8:
        notif_pb = parse_pb(pb_first_bytes(pkt, 9) or b"")
        nid_pb = parse_pb(pb_first_bytes(notif_pb, 2) or b"")
        return {
            "type": "notif_open_on_phone",
            "id": pb_first_int(nid_pb, 1),
            "package": (pb_first_bytes(nid_pb, 2) or b"").decode("utf-8", "replace"),
        }
    if ptype == 7 and pid == 1:
        notif_pb = parse_pb(pb_first_bytes(pkt, 9) or b"")
        dis_pb = parse_pb(pb_first_bytes(notif_pb, 4) or b"")
        ids = [pb_first_int(parse_pb(raw), 1) for raw in pb_all_bytes(dis_pb, 1)]
        return {"type": "notif_dismiss", "ids": ids}
    if ptype == 2 and pid == 17:
        sys_pb = parse_pb(pb_first_bytes(pkt, 4) or b"")
        val = pb_first_int(sys_pb, 5)
        return {"type": "find_phone", "active": val == 0}
    if ptype == 2 and pid == 8:
        return {"type": "camera_shutter"}
    if ptype == 2 and pid == 79:
        return {"type": "device_state"}
    if ptype == 10 and pid == 3:
        return {"type": "weather_request"}
    if ptype == 20 and pid == 2:
        return {"type": "rpk_installed"}
    if ptype == 20 and pid in (8, 9):
        rpk_pb = parse_pb(pb_first_bytes(pkt, 22) or b"")
        msg_pb = parse_pb(pb_first_bytes(rpk_pb, 9) or b"")
        app_pb = parse_pb(pb_first_bytes(msg_pb, 1) or b"")
        app_id = (pb_first_bytes(app_pb, 1) or b"").decode("utf-8", "replace")
        raw_pl = pb_first_bytes(msg_pb, 2) or b""
        text = raw_pl.decode("utf-8", "replace")
        parsed_json: Any = None
        if text.lstrip().startswith(("{", "[")):
            try:
                parsed_json = json.loads(text)
            except Exception:
                parsed_json = None
        elif text.lstrip().startswith('"'):
            try:
                inner = json.loads(text)
                if isinstance(inner, str) and inner.lstrip().startswith(("{", "[")):
                    parsed_json = json.loads(inner)
                else:
                    parsed_json = inner
            except Exception:
                parsed_json = None
        return {"type": "rpk_message", "pid": pid, "app_id": app_id, "text": text, "data": parsed_json}
    if ptype == 20 and pid == 6:
        rpk_pb = parse_pb(pb_first_bytes(pkt, 22) or b"")
        info_pb = parse_pb(pb_first_bytes(rpk_pb, 5) or b"")
        app_id = (pb_first_bytes(info_pb, 1) or b"").decode("utf-8", "replace")
        sha = pb_first_bytes(info_pb, 2) or b""
        return {"type": "rpk_status_request", "pid": 6, "app_id": app_id, "sha_hex": sha.hex()}
    if ptype == 20 and pid == 7:
        rpk_pb = parse_pb(pb_first_bytes(pkt, 22) or b"")
        st_pb = parse_pb(pb_first_bytes(rpk_pb, 8) or b"")
        info_pb = parse_pb(pb_first_bytes(st_pb, 1) or b"")
        app_id = (pb_first_bytes(info_pb, 1) or b"").decode("utf-8", "replace")
        sha = pb_first_bytes(info_pb, 2) or b""
        status = pb_first_int(st_pb, 2)
        return {"type": "rpk_status_report", "pid": 7, "app_id": app_id, "sha_hex": sha.hex(), "status": status}
    if ptype == 20 and pid in (4, 5):
        rpk_pb = parse_pb(pb_first_bytes(pkt, 22) or b"")
        app_id = ""
        sha = b""
        for f in (6, 7, 8, 9, 5):
            sub_raw = pb_first_bytes(rpk_pb, f)
            if not sub_raw:
                continue
            try:
                sub_pb = parse_pb(sub_raw)
            except ValueError:
                continue
            if f == 5:
                cand_id = (pb_first_bytes(sub_pb, 1) or b"").decode("utf-8", "replace")
                if cand_id:
                    app_id = cand_id
                    sha = pb_first_bytes(sub_pb, 2) or b""
                    break
            else:
                ref_raw = pb_first_bytes(sub_pb, 1)
                if ref_raw:
                    try:
                        ref_pb = parse_pb(ref_raw)
                        cand_id = (pb_first_bytes(ref_pb, 1) or b"").decode("utf-8", "replace")
                        if cand_id:
                            app_id = cand_id
                            sha = pb_first_bytes(ref_pb, 2) or b""
                            break
                    except ValueError:
                        pass
                cand_id = (pb_first_bytes(sub_pb, 2) or b"").decode("utf-8", "replace")
                if cand_id:
                    app_id = cand_id
                    break
        return {"type": "rpk_handshake", "pid": pid, "app_id": app_id, "sha_hex": sha.hex()}
    if ptype == 20:
        rpk_pb = parse_pb(pb_first_bytes(pkt, 22) or b"")
        return {"type": "rpk_raw", "pid": pid, "keys": sorted(rpk_pb.keys())}
    return None


def _summarize_pkt(pkt: Dict[int, List[Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k in sorted(pkt.keys()):
        items: List[Any] = []
        for v in pkt[k]:
            if isinstance(v, bytes):
                h = v[:64].hex()
                items.append(h if len(v) <= 64 else f"{h}...({len(v)}B)")
            else:
                items.append(v)
        out[str(k)] = items[0] if len(items) == 1 else items
    return out


def parse_rpk_metadata(rpk_bytes: bytes) -> Dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(rpk_bytes), "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    md5_raw = hashlib.md5(rpk_bytes).digest()
    return {
        "id": str(manifest["package"]),
        "name": str(manifest.get("name") or manifest["package"]),
        "version_name": str(manifest.get("versionName") or "1.0.0"),
        "version_code": int(manifest.get("versionCode") or 1),
        "size": len(rpk_bytes),
        "md5": md5_raw,
        "md5_hex": md5_raw.hex(),
    }
