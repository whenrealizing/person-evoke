from __future__ import annotations

import datetime
import re
from typing import Optional

from evoke.config import MODE_ALIASES


def now_dt() -> datetime.datetime:
    return datetime.datetime.now()


def now_str() -> str:
    return now_dt().strftime("%Y-%m-%d %H:%M:%S")


def ts_to_str(ts: int) -> str:
    return datetime.datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%S")


def parse_hhmm(val: str) -> tuple[int, int, str]:
    m = re.match(r"^\s*(\d{1,2})[:：](\d{1,2})\s*$", val)
    if not m:
        raise ValueError(f"无效时间格式: {val}（应为 HH:MM）")
    h, mn = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mn <= 59):
        raise ValueError(f"时间超出范围: {val}")
    return h, mn, f"{h:02d}:{mn:02d}"


def parse_date_str(val: str) -> str:
    s = val.strip()
    dt = datetime.date.fromisoformat(s)
    return dt.isoformat()


def parse_dt(val: str) -> datetime.datetime:
    s = val.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError(f"无效日期时间格式: {val}（应为 YYYY-MM-DD HH:MM）")


def normalize_dt_str(val: str, allow_empty: bool = False) -> str:
    if allow_empty and not val.strip():
        return ""
    return parse_dt(val).strftime("%Y-%m-%d %H:%M")


def normalize_mode(raw: Optional[str], default: str = "everyday") -> str:
    if not raw:
        return default
    cleaned = raw.strip().lower()
    return MODE_ALIASES.get(cleaned, MODE_ALIASES.get(raw.strip(), default))


def normalize_mac(mac: str) -> str:
    parts = [p.strip().lower() for p in (mac or "").split(":")]
    if len(parts) == 6 and all(re.fullmatch(r"[0-9a-f]{1,2}", p) for p in parts):
        return ":".join(p.zfill(2) for p in parts)
    return (mac or "").strip().lower()


def parse_ts_safe(ts_str: str) -> Optional[datetime.datetime]:
    if not ts_str:
        return None
    s = ts_str.strip().replace("T", " ")[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None
