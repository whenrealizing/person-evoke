import asyncio
import json
import os
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from mcp.server.mcpserver import MCPServer

from miwear_v2 import MiBandV2Session

mcp = MCPServer("person-evoke-band")
EVOKE_WEB_URL = os.environ.get("EVOKE_WEB_URL", "http://host.docker.internal:18765").rstrip("/")


def _web_request(method: str, path: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 20.0) -> Dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{EVOKE_WEB_URL}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
        method=method.upper(),
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _creds() -> tuple[str, str]:
    uuid = os.environ.get("BAND_UUID", "")
    key = os.environ.get("BAND_AUTH_KEY", "")
    if not uuid or not key:
        raise RuntimeError("BAND_UUID and BAND_AUTH_KEY environment variables are required")
    return uuid, key


def _parse_hhmm(val: str) -> tuple[int, int]:
    parts = val.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid HH:MM time: {val}")
    return int(parts[0]), int(parts[1])


@mcp.tool()
async def band_get_battery() -> Dict[str, Any]:
    """Read current battery percentage and charging state from the Xiaomi Smart Band 9 Pro."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.get_battery()


@mcp.tool()
async def band_get_device_info() -> Dict[str, Any]:
    """Read serial number, firmware version, and model string from the Xiaomi Smart Band 9 Pro."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.get_device_info()


@mcp.tool()
async def band_find_vibrate(duration_sec: float = 2.5) -> Dict[str, Any]:
    """Make the Xiaomi Smart Band 9 Pro vibrate using the find-band alert for duration_sec seconds."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.vibrate_pulse(duration_sec=duration_sec)


@mcp.tool()
async def band_send_notification(title: str, message: str, app_name: str = "Person Evoke") -> Dict[str, Any]:
    """Push a custom notification card to the Xiaomi Smart Band 9 Pro screen."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.send_notification(title=title, message=message, app_name=app_name)


@mcp.tool()
async def band_get_realtime_stats(wait_sec: float = 18.0) -> Dict[str, Any]:
    """Read today's steps, calories, standing hours, and live heart rate from the Xiaomi Smart Band 9 Pro."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.get_realtime_stats(wait_sec=wait_sec)


@mcp.tool()
async def band_get_alarms() -> Dict[str, Any]:
    """List native alarms currently configured on the Xiaomi Smart Band 9 Pro."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.get_alarms()


@mcp.tool()
async def band_add_alarm(
    hour: int,
    minute: int,
    label: str = "闹钟",
    mode: str = "everyday",
    week_days: int = 0,
    enabled: bool = True,
) -> Dict[str, Any]:
    """Add a native alarm to the Xiaomi Smart Band 9 Pro (mode: once, everyday, workday, holiday, mon_to_fri, custom)."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.add_alarm(hour=hour, minute=minute, label=label, mode=mode, week_days=week_days, enabled=enabled)


@mcp.tool()
async def band_remove_alarm(alarm_id: int) -> Dict[str, Any]:
    """Delete a native alarm from the Xiaomi Smart Band 9 Pro by alarm_id."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.remove_alarm(alarm_id=alarm_id)


@mcp.tool()
async def band_get_snapshot(stats_wait_sec: float = 18.0) -> Dict[str, Any]:
    """One-call live snapshot from the Xiaomi Smart Band 9 Pro: battery, device info, alarms, reminders, sedentary, screen-on setting, and realtime stats."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.sync_all_state(stats_wait_sec=stats_wait_sec)


@mcp.tool()
async def band_alert(
    title: str,
    message: str,
    level: str = "normal",
    app_name: str = "Person Evoke",
) -> Dict[str, Any]:
    """Send a supervised alert notification + graded vibration to the band (level: gentle, normal, urgent)."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.send_alert(title=title, message=message, level=level, app_name=app_name)


@mcp.tool()
async def band_set_screen_on_notifications(enabled: bool) -> Dict[str, Any]:
    """Enable or disable waking the band screen when notifications arrive."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.set_screen_on_notifications(enabled=enabled)


@mcp.tool()
async def band_update_alarm(
    alarm_id: int,
    hour: int,
    minute: int,
    label: str = "闹钟",
    mode: str = "everyday",
    week_days: int = 0,
    enabled: bool = True,
) -> Dict[str, Any]:
    """Update an existing native alarm on the Xiaomi Smart Band 9 Pro by alarm_id."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.update_alarm(
            alarm_id=alarm_id, hour=hour, minute=minute, label=label, mode=mode, week_days=week_days, enabled=enabled
        )


@mcp.tool()
async def band_get_reminders() -> Dict[str, Any]:
    """List native schedule reminders currently stored on the Xiaomi Smart Band 9 Pro."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.get_reminders()


@mcp.tool()
async def band_add_reminder(
    date_str: str,
    time_str: str,
    title: str,
    mode: str = "once",
    repeat_flags: Optional[int] = None,
) -> Dict[str, Any]:
    """Add a native schedule reminder to the band (date_str: YYYY-MM-DD, time_str: HH:MM, mode: once/everyday/weekly/monthly/yearly)."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.add_reminder(
            date_str=date_str, time_str=time_str, title=title, repeat_mode=mode, repeat_flags=repeat_flags
        )


@mcp.tool()
async def band_update_reminder(
    reminder_id: int,
    date_str: str,
    time_str: str,
    title: str,
    mode: str = "once",
    repeat_flags: Optional[int] = None,
) -> Dict[str, Any]:
    """Update an existing native schedule reminder on the band by reminder_id."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.update_reminder(
            reminder_id=reminder_id,
            date_str=date_str,
            time_str=time_str,
            title=title,
            repeat_mode=mode,
            repeat_flags=repeat_flags,
        )


@mcp.tool()
async def band_remove_reminder(reminder_id: int) -> Dict[str, Any]:
    """Delete a native schedule reminder from the band by reminder_id."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.remove_reminder(reminder_id=reminder_id)


@mcp.tool()
async def band_sync_calendar(events: List[Dict[str, Any]], disabled: bool = False) -> Dict[str, Any]:
    """Sync up to 50 calendar events to the band (each event: {title, description, location, start, end, all_day, notify_minutes_before})."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.sync_calendar(events=events, disabled=disabled)


@mcp.tool()
async def band_set_music_hud(
    track: str,
    artist: str = "Person Evoke",
    state: int = 1,
    volume: int = 80,
) -> Dict[str, Any]:
    """Push a custom status card to the band's Music Control screen (state: 0=stopped, 1=playing, 2=paused)."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.set_music_info(state=state, track=track, artist=artist, volume=volume)


@mcp.tool()
async def band_get_dnd() -> Dict[str, Any]:
    """Read Do Not Disturb status from the Xiaomi Smart Band 9 Pro."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.get_dnd()


@mcp.tool()
async def band_set_dnd(enabled: bool) -> Dict[str, Any]:
    """Enable or disable Do Not Disturb mode on the Xiaomi Smart Band 9 Pro."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.set_dnd(enabled=enabled)


@mcp.tool()
async def band_sync_weather(city: str = "") -> Dict[str, Any]:
    """Fetch live weather and push it to the Xiaomi Smart Band 9 Pro watchface via web service."""
    payload = {"city": city} if city else {}
    return await asyncio.to_thread(_web_request, "POST", "/api/band/weather/sync", payload)


@mcp.tool()
async def agent_apply_scene(scene: str) -> Dict[str, Any]:
    """Apply a coordinated scene preset: deep_focus, daily, or rest."""
    return await asyncio.to_thread(_web_request, "POST", "/api/scenes/apply", {"scene": scene})


@mcp.tool()
async def agent_run_command(text: str) -> Dict[str, Any]:
    """Execute a natural-language command through Person Evoke Agent."""
    return await asyncio.to_thread(_web_request, "POST", "/api/agent/command", {"text": text})


@mcp.tool()
async def band_get_sedentary() -> Dict[str, Any]:
    """Read the native sedentary reminder settings from the Xiaomi Smart Band 9 Pro."""
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.get_sedentary()


@mcp.tool()
async def band_set_sedentary(
    on: bool,
    start_time: str = "09:00",
    end_time: str = "18:30",
    no_disturb_lunch: bool = True,
    lunch_start: str = "12:00",
    lunch_end: str = "14:00",
    stretch_guide: Optional[int] = None,
) -> Dict[str, Any]:
    """Configure the native sedentary reminder on the Xiaomi Smart Band 9 Pro."""
    sh, sm = _parse_hhmm(start_time)
    eh, em = _parse_hhmm(end_time)
    lsh, lsm = _parse_hhmm(lunch_start)
    leh, lem = _parse_hhmm(lunch_end)
    uuid, key = _creds()
    async with MiBandV2Session(uuid, key) as band:
        return await band.set_sedentary(
            on=on,
            start_hour=sh,
            start_minute=sm,
            end_hour=eh,
            end_minute=em,
            no_disturb_lunch=no_disturb_lunch,
            lunch_start_hour=lsh,
            lunch_start_minute=lsm,
            lunch_end_hour=leh,
            lunch_end_minute=lem,
            stretch_guide=stretch_guide,
        )


@mcp.tool()
async def context_get_now() -> Dict[str, Any]:
    """Get real-time multi-device user context: presence state, location label, active Mac app/idle/lock, band battery/steps/HR, focus session, and connected devices."""
    return await asyncio.to_thread(_web_request, "GET", "/api/context/now")


@mcp.tool()
async def context_get_daily_timeline(date: str = "") -> Dict[str, Any]:
    """Get the fused, deduplicated cross-device daily timeline (YYYY-MM-DD, defaults to today) with state/device/location summaries."""
    qs = f"?date={urllib.parse.quote(date.strip())}&rebuild=1" if date and date.strip() else "?rebuild=1"
    return await asyncio.to_thread(_web_request, "GET", f"/api/timeline{qs}")


@mcp.tool()
async def context_get_devices() -> Dict[str, Any]:
    """List all registered electronic devices (Mac, Xiaomi Band 9 Pro, synced iPhone/external devices) with status, location, battery, and last seen time."""
    return await asyncio.to_thread(_web_request, "GET", "/api/devices")


@mcp.tool()
async def context_get_activity_stats(days: int = 7) -> Dict[str, Any]:
    """Get multi-day aggregated activity statistics across devices, states (focus/distraction/neutral/idle), top activities, and daily wearable health metrics."""
    d = max(1, min(int(days), 90))
    return await asyncio.to_thread(_web_request, "GET", f"/api/context/stats?days={d}")


@mcp.tool()
async def context_label_current_place(label: str, note: str = "") -> Dict[str, Any]:
    """Bind the currently detected router MAC address to a semantic place name (e.g. '家', '公司', '工作室') for automatic zero-permission location tagging."""
    return await asyncio.to_thread(_web_request, "POST", "/api/places", {"label": label, "note": note})


@mcp.tool()
async def band_sync_health_files(include_past: bool = True, max_files: int = 24) -> Dict[str, Any]:
    """Sync historical health files (SpO2, stress, sleep stages, respiratory rate, minute-level HR) from the Xiaomi Smart Band 9 Pro."""
    qs = f"?include_past={'true' if include_past else 'false'}&max_files={int(max_files)}"
    try:
        return await asyncio.to_thread(_web_request, "POST", f"/api/band/health/sync{qs}", {}, 60.0)
    except Exception:
        uuid, key = _creds()
        async with MiBandV2Session(uuid, key) as band:
            return await band.sync_health_files(include_past=include_past, max_files=max_files)


@mcp.tool()
async def band_get_health_config() -> Dict[str, Any]:
    """Read hardware SpO2, stress, and continuous heart-rate monitoring settings from the Xiaomi Smart Band 9 Pro."""
    try:
        return await asyncio.to_thread(_web_request, "GET", "/api/band/health/config")
    except Exception:
        uuid, key = _creds()
        async with MiBandV2Session(uuid, key) as band:
            return await band.get_health_config()


@mcp.tool()
async def band_set_health_config(
    spo2_mode: Optional[int] = None,
    stress_all_day: Optional[bool] = None,
    hr_enabled: Optional[bool] = None,
    hr_interval: Optional[int] = None,
) -> Dict[str, Any]:
    """Configure hardware SpO2 (0=off, 1=sleep_only, 2=all_day), all-day stress tracking, and continuous HR interval (0=smart, 1, 10, 30 min)."""
    payload: Dict[str, Any] = {}
    if spo2_mode is not None:
        payload["spo2_mode"] = int(spo2_mode)
    if stress_all_day is not None:
        payload["stress_all_day"] = bool(stress_all_day)
    if hr_enabled is not None:
        payload["hr_enabled"] = bool(hr_enabled)
    if hr_interval is not None:
        payload["hr_interval"] = int(hr_interval)
    try:
        return await asyncio.to_thread(_web_request, "PUT", "/api/band/health/config", payload)
    except Exception:
        uuid, key = _creds()
        async with MiBandV2Session(uuid, key) as band:
            if spo2_mode is not None:
                await band.set_spo2_config(mode=int(spo2_mode))
            if stress_all_day is not None:
                await band.set_stress_config(all_day_tracking=bool(stress_all_day))
            if hr_enabled is not None or hr_interval is not None:
                await band.set_heart_rate_config(enabled=hr_enabled, interval=hr_interval)
            return await band.get_health_config()


if __name__ == "__main__":
    mcp.run(transport="stdio")
