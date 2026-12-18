from __future__ import annotations

import asyncio
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

import httpx

from evoke.db import db
from evoke.miwear import wmo_to_xiaomi_condition
from evoke.services.band_manager import band_manager
from evoke.state import app_state, event_bus
from evoke.utils import now_dt, now_str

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


def wind_kmh_to_beaufort(kmh: float) -> int:
    thresholds = (1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118)
    for idx, t in enumerate(thresholds):
        if kmh < t:
            return idx
    return 12


async def http_get_json(url: str, timeout: float = 6.0, retries: int = 2) -> Dict[str, Any]:
    last_exc: Optional[Exception] = None
    async with httpx.AsyncClient(
        timeout=timeout,
        headers={"User-Agent": "PersonEvoke/1.0"},
        follow_redirects=True,
    ) as client:
        for idx in range(max(1, retries)):
            try:
                resp = await client.get(url)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                last_exc = exc
                if idx + 1 < retries:
                    await asyncio.sleep(0.25)
    assert last_exc is not None
    raise last_exc


async def geocode_city(city: str) -> Tuple[str, float, float]:
    c = (city or "Beijing").strip()
    key = c.lower()
    if key in _CITY_COORDS_FALLBACK:
        return _CITY_COORDS_FALLBACK[key]
    url = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(c)}&count=1&language=zh&format=json"
    try:
        data = await http_get_json(url, timeout=5.0)
        res = data.get("results") or []
        if res:
            top = res[0]
            return str(top.get("name") or c), float(top["latitude"]), float(top["longitude"])
    except Exception:
        pass
    return c, 39.9042, 116.4074


async def fetch_open_meteo(city: str, lat: float, lon: float) -> Dict[str, Any]:
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat:.4f}&longitude={lon:.4f}"
        "&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m,wind_direction_10m,surface_pressure"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset"
        "&timezone=auto&forecast_days=5"
    )
    data = await http_get_json(url, timeout=6.0)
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
            "wind_level": wind_kmh_to_beaufort(float(cur.get("wind_speed_10m", 8.0))),
            "wind_dir": str(int(round(float(cur.get("wind_direction_10m", 0))))),
            "pressure_hpa": float(cur.get("surface_pressure", 1013.0)),
        },
        "daily": daily_list,
        "fetched_at": now_str(),
    }


async def sync_weather_to_band(
    city: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    source: str = "web",
) -> Dict[str, Any]:
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        target_city = (city or str(cfg.get("weather_city") or "Beijing")).strip()
        if city and (lat is None or lon is None):
            resolved_city, resolved_lat, resolved_lon = await geocode_city(target_city)
            db.save_monitor_config(
                conn, {"weather_city": resolved_city, "weather_lat": resolved_lat, "weather_lon": resolved_lon}
            )
        else:
            resolved_city = target_city
            resolved_lat = float(lat if lat is not None else cfg.get("weather_lat", 39.9042))
            resolved_lon = float(lon if lon is not None else cfg.get("weather_lon", 116.4074))

    weather_data = await fetch_open_meteo(resolved_city, resolved_lat, resolved_lon)
    sync_res = await band_manager.run(
        lambda band: band.sync_weather(resolved_city, weather_data["current"], weather_data["daily"])
    )
    app_state.cached_weather = {**weather_data, "band_sync": sync_res}
    app_state.last_weather_sync_at = now_dt()
    db.log_action(
        source,
        "sync_weather",
        "ok",
        f"{resolved_city} {weather_data['current']['temp_c']}°C {weather_data['current']['condition_text']}",
    )
    event_bus.broadcast("weather_update", app_state.cached_weather)
    return {"ok": True, "weather": app_state.cached_weather}


async def auto_locate_weather() -> Dict[str, Any]:
    geo = await http_get_json("http://ip-api.com/json/?lang=zh-CN", timeout=5.0, retries=2)
    if geo.get("status") != "success":
        raise RuntimeError(geo.get("message") or "IP 定位返回失败")
    city = str(geo.get("city") or geo.get("regionName") or "Beijing").strip()
    lat = float(geo["lat"])
    lon = float(geo["lon"])
    with db.connect() as conn:
        db.save_monitor_config(conn, {"weather_city": city, "weather_lat": lat, "weather_lon": lon})
    res = await sync_weather_to_band(city=city, lat=lat, lon=lon, source="auto_locate")
    return {"ok": True, "location": {"city": city, "country": geo.get("country"), "lat": lat, "lon": lon}, **res}
