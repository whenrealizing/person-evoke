from __future__ import annotations

import urllib.parse
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx
from mcp.server.mcpserver import MCPServer

from evoke.config import get_settings, require_band_creds
from evoke.miwear import MiBandV2Session
from evoke.utils import parse_hhmm

mcp = MCPServer("person-evoke-band")


async def _web_request(
    method: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    base_url = get_settings().evoke_web_url.rstrip("/")
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.request(method.upper(), f"{base_url}{path}", json=payload)
        resp.raise_for_status()
        return resp.json()


async def _band_web_or_direct(
    method: str,
    path: str,
    direct_fn: Callable[[MiBandV2Session], Awaitable[Dict[str, Any]]],
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 25.0,
) -> Dict[str, Any]:
    """Prefer the running Web API (shares BandManager & ble_lock); fall back to direct BLE if unreachable."""
    try:
        return await _web_request(method, path, payload=payload, timeout=timeout)
    except httpx.RequestError:
        uuid, key = require_band_creds()
        async with MiBandV2Session(uuid, key) as band:
            return await direct_fn(band)


@mcp.tool()
async def band_get_battery() -> Dict[str, Any]:
    """Read current battery percentage and charging state from the Xiaomi Smart Band 9 Pro."""
    async def _via_web_or_direct() -> Dict[str, Any]:
        try:
            res = await _web_request("GET", "/api/band/status")
            return res.get("battery") or res
        except httpx.RequestError:
            uuid, key = require_band_creds()
            async with MiBandV2Session(uuid, key) as band:
                return await band.get_battery()

    return await _via_web_or_direct()


@mcp.tool()
async def band_get_device_info() -> Dict[str, Any]:
    """Read serial number, firmware version, and model string from the Xiaomi Smart Band 9 Pro."""
    try:
        res = await _web_request("GET", "/api/band/status")
        return res.get("info") or res
    except httpx.RequestError:
        uuid, key = require_band_creds()
        async with MiBandV2Session(uuid, key) as band:
            return await band.get_device_info()


@mcp.tool()
async def band_find_vibrate(duration_sec: float = 2.5) -> Dict[str, Any]:
    """Make the Xiaomi Smart Band 9 Pro vibrate using the find-band alert for duration_sec seconds."""
    return await _band_web_or_direct(
        "POST",
        "/api/band/vibrate",
        lambda band: band.vibrate_pulse(duration_sec=duration_sec),
        payload={"duration_sec": duration_sec},
    )


@mcp.tool()
async def band_send_notification(title: str, message: str, app_name: str = "Person Evoke") -> Dict[str, Any]:
    """Push a custom notification card to the Xiaomi Smart Band 9 Pro screen."""
    return await _band_web_or_direct(
        "POST",
        "/api/band/notify",
        lambda band: band.send_notification(title=title, message=message, app_name=app_name),
        payload={"title": title, "message": message, "app_name": app_name, "level": "gentle"},
    )


@mcp.tool()
async def band_get_realtime_stats(wait_sec: float = 18.0) -> Dict[str, Any]:
    """Read today's steps, calories, standing hours, and live heart rate from the Xiaomi Smart Band 9 Pro."""
    try:
        res = await _web_request("GET", f"/api/band/stats?wait={float(wait_sec)}", timeout=max(25.0, wait_sec + 10.0))
        return res.get("stats") or res
    except httpx.RequestError:
        uuid, key = require_band_creds()
        async with MiBandV2Session(uuid, key) as band:
            return await band.get_realtime_stats(wait_sec=wait_sec)


@mcp.tool()
async def band_get_alarms() -> Dict[str, Any]:
    """List native alarms currently configured on the Xiaomi Smart Band 9 Pro."""
    return await _band_web_or_direct("GET", "/api/band/alarms", lambda band: band.get_alarms())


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
    return await _band_web_or_direct(
        "POST",
        "/api/band/alarms",
        lambda band: band.add_alarm(hour=hour, minute=minute, label=label, mode=mode, week_days=week_days, enabled=enabled),
        payload={"time": f"{int(hour):02d}:{int(minute):02d}", "label": label, "mode": mode, "week_days": week_days, "enabled": enabled},
    )


@mcp.tool()
async def band_remove_alarm(alarm_id: int) -> Dict[str, Any]:
    """Delete a native alarm from the Xiaomi Smart Band 9 Pro by alarm_id."""
    return await _band_web_or_direct(
        "DELETE",
        f"/api/band/alarms/{int(alarm_id)}",
        lambda band: band.remove_alarm(alarm_id=alarm_id),
    )


@mcp.tool()
async def band_get_snapshot(stats_wait_sec: float = 18.0) -> Dict[str, Any]:
    """One-call live snapshot from the Xiaomi Smart Band 9 Pro: battery, device info, alarms, reminders, sedentary, screen-on setting, and realtime stats."""
    return await _band_web_or_direct(
        "GET",
        f"/api/band/sync-all?wait={float(stats_wait_sec)}",
        lambda band: band.sync_all_state(stats_wait_sec=stats_wait_sec),
        timeout=max(30.0, stats_wait_sec + 15.0),
    )


@mcp.tool()
async def band_alert(
    title: str,
    message: str,
    level: str = "normal",
    app_name: str = "Person Evoke",
) -> Dict[str, Any]:
    """Send a supervised alert notification + graded vibration to the band (level: gentle, normal, urgent)."""
    return await _band_web_or_direct(
        "POST",
        "/api/band/notify",
        lambda band: band.send_alert(title=title, message=message, level=level, app_name=app_name),
        payload={"title": title, "message": message, "level": level, "app_name": app_name},
    )


@mcp.tool()
async def band_set_screen_on_notifications(enabled: bool) -> Dict[str, Any]:
    """Enable or disable waking the band screen when notifications arrive."""
    return await _band_web_or_direct(
        "PUT",
        "/api/band/screen-on",
        lambda band: band.set_screen_on_notifications(enabled=enabled),
        payload={"enabled": enabled},
    )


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
    return await _band_web_or_direct(
        "PUT",
        f"/api/band/alarms/{int(alarm_id)}",
        lambda band: band.update_alarm(
            alarm_id=alarm_id, hour=hour, minute=minute, label=label, mode=mode, week_days=week_days, enabled=enabled
        ),
        payload={"time": f"{int(hour):02d}:{int(minute):02d}", "label": label, "mode": mode, "week_days": week_days, "enabled": enabled},
    )


@mcp.tool()
async def band_get_reminders() -> Dict[str, Any]:
    """List native schedule reminders currently stored on the Xiaomi Smart Band 9 Pro."""
    return await _band_web_or_direct("GET", "/api/band/reminders", lambda band: band.get_reminders())


@mcp.tool()
async def band_add_reminder(
    date_str: str,
    time_str: str,
    title: str,
    mode: str = "once",
    repeat_flags: Optional[int] = None,
) -> Dict[str, Any]:
    """Add a native schedule reminder to the band (date_str: YYYY-MM-DD, time_str: HH:MM, mode: once/everyday/weekly/monthly/yearly)."""
    return await _band_web_or_direct(
        "POST",
        "/api/band/reminders",
        lambda band: band.add_reminder(
            date_str=date_str, time_str=time_str, title=title, repeat_mode=mode, repeat_flags=repeat_flags
        ),
        payload={"date": date_str, "time": time_str, "title": title, "mode": mode, "repeat_flags": repeat_flags},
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
    return await _band_web_or_direct(
        "PUT",
        f"/api/band/reminders/{int(reminder_id)}",
        lambda band: band.update_reminder(
            reminder_id=reminder_id,
            date_str=date_str,
            time_str=time_str,
            title=title,
            repeat_mode=mode,
            repeat_flags=repeat_flags,
        ),
        payload={"date": date_str, "time": time_str, "title": title, "mode": mode, "repeat_flags": repeat_flags},
    )


@mcp.tool()
async def band_remove_reminder(reminder_id: int) -> Dict[str, Any]:
    """Delete a native schedule reminder from the band by reminder_id."""
    return await _band_web_or_direct(
        "DELETE",
        f"/api/band/reminders/{int(reminder_id)}",
        lambda band: band.remove_reminder(reminder_id=reminder_id),
    )


@mcp.tool()
async def band_sync_calendar(events: List[Dict[str, Any]], disabled: bool = False) -> Dict[str, Any]:
    """Sync up to 50 calendar events to the band (each event: {title, description, location, start, end, all_day, notify_minutes_before})."""
    uuid, key = require_band_creds()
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
    return await _band_web_or_direct(
        "POST",
        "/api/band/music-hud",
        lambda band: band.set_music_info(state=state, track=track, artist=artist, volume=volume),
        payload={"state": state, "track": track, "artist": artist, "volume": volume, "notify_screen": False},
    )


@mcp.tool()
async def band_get_dnd() -> Dict[str, Any]:
    """Read Do Not Disturb status from the Xiaomi Smart Band 9 Pro."""
    return await _band_web_or_direct("GET", "/api/band/dnd", lambda band: band.get_dnd())


@mcp.tool()
async def band_set_dnd(enabled: bool) -> Dict[str, Any]:
    """Enable or disable Do Not Disturb mode on the Xiaomi Smart Band 9 Pro."""
    return await _band_web_or_direct(
        "PUT",
        "/api/band/dnd",
        lambda band: band.set_dnd(enabled=enabled),
        payload={"enabled": enabled},
    )


@mcp.tool()
async def band_sync_weather(city: str = "") -> Dict[str, Any]:
    """Fetch live weather and push it to the Xiaomi Smart Band 9 Pro watchface via web service."""
    payload = {"city": city} if city else {}
    return await _web_request("POST", "/api/band/weather/sync", payload=payload)


@mcp.tool()
async def agent_apply_scene(scene: str) -> Dict[str, Any]:
    """Apply a coordinated scene preset: deep_focus, daily, or rest."""
    return await _web_request("POST", "/api/scenes/apply", payload={"scene": scene})


@mcp.tool()
async def agent_run_command(text: str) -> Dict[str, Any]:
    """Execute a natural-language command through Person Evoke Agent."""
    return await _web_request("POST", "/api/agent/command", payload={"text": text})


@mcp.tool()
async def band_get_sedentary() -> Dict[str, Any]:
    """Read the native sedentary reminder settings from the Xiaomi Smart Band 9 Pro."""
    return await _band_web_or_direct("GET", "/api/band/sedentary", lambda band: band.get_sedentary())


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
    sh, sm, _ = parse_hhmm(start_time)
    eh, em, _ = parse_hhmm(end_time)
    lsh, lsm, _ = parse_hhmm(lunch_start)
    leh, lem, _ = parse_hhmm(lunch_end)
    return await _band_web_or_direct(
        "PUT",
        "/api/band/sedentary",
        lambda band: band.set_sedentary(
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
        ),
        payload={
            "on": on,
            "start_time": start_time,
            "end_time": end_time,
            "no_disturb_lunch": no_disturb_lunch,
            "lunch_start": lunch_start,
            "lunch_end": lunch_end,
            "stretch_guide": stretch_guide,
        },
    )


@mcp.tool()
async def context_get_now() -> Dict[str, Any]:
    """Get real-time multi-device user context: presence state, location label, active Mac app/idle/lock, band battery/steps/HR, focus session, and connected devices."""
    return await _web_request("GET", "/api/context/now")


@mcp.tool()
async def context_get_daily_timeline(date: str = "") -> Dict[str, Any]:
    """Get the fused, deduplicated cross-device daily timeline (YYYY-MM-DD, defaults to today) with state/device/location summaries."""
    qs = f"?date={urllib.parse.quote(date.strip())}&rebuild=1" if date and date.strip() else "?rebuild=1"
    return await _web_request("GET", f"/api/timeline{qs}")


@mcp.tool()
async def context_get_devices() -> Dict[str, Any]:
    """List all registered electronic devices (Mac, Xiaomi Band 9 Pro, synced iPhone/external devices) with status, location, battery, and last seen time."""
    return await _web_request("GET", "/api/devices")


@mcp.tool()
async def context_get_activity_stats(days: int = 7) -> Dict[str, Any]:
    """Get multi-day aggregated activity statistics across devices, states (focus/distraction/neutral/idle), top activities, and daily wearable health metrics."""
    d = max(1, min(int(days), 90))
    return await _web_request("GET", f"/api/context/stats?days={d}")


@mcp.tool()
async def context_label_current_place(label: str, note: str = "") -> Dict[str, Any]:
    """Bind the currently detected router MAC address to a semantic place name (e.g. '家', '公司', '工作室') for automatic zero-permission location tagging."""
    return await _web_request("POST", "/api/places", payload={"label": label, "note": note})


@mcp.tool()
async def band_sync_health_files(include_past: bool = True, max_files: int = 24) -> Dict[str, Any]:
    """Sync historical health files (SpO2, stress, sleep stages, respiratory rate, minute-level HR) from the Xiaomi Smart Band 9 Pro."""
    qs = f"?include_past={'true' if include_past else 'false'}&max_files={int(max_files)}"
    return await _band_web_or_direct(
        "POST",
        f"/api/band/health/sync{qs}",
        lambda band: band.sync_health_files(include_past=include_past, max_files=max_files),
        payload={},
        timeout=60.0,
    )


@mcp.tool()
async def band_get_health_config() -> Dict[str, Any]:
    """Read hardware SpO2, stress, and continuous heart-rate monitoring settings from the Xiaomi Smart Band 9 Pro."""
    return await _band_web_or_direct("GET", "/api/band/health/config", lambda band: band.get_health_config())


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

    async def _direct(band: MiBandV2Session) -> Dict[str, Any]:
        if spo2_mode is not None:
            await band.set_spo2_config(mode=int(spo2_mode))
        if stress_all_day is not None:
            await band.set_stress_config(all_day_tracking=bool(stress_all_day))
        if hr_enabled is not None or hr_interval is not None:
            await band.set_heart_rate_config(enabled=hr_enabled, interval=hr_interval)
        return await band.get_health_config()

    return await _band_web_or_direct("PUT", "/api/band/health/config", _direct, payload=payload)


@mcp.tool()
async def evoke_get_workbench(date: str = "") -> Dict[str, Any]:
    """Get Today Workbench 4-state view: energy score, recommended mode (normal/recovery), core 1h progress, top 3 tasks, and 8m first step."""
    qs = f"?date={urllib.parse.quote(date.strip())}" if date and date.strip() else ""
    return await _web_request("GET", f"/api/workbench{qs}")


@mcp.tool()
async def evoke_get_review_bundle(date: str = "", days: int = 7) -> Dict[str, Any]:
    """One-call full review bundle for on-demand AI analysis: health/sleep, energy score, screen study vs build vs distraction breakdown, tasks, goals/output balance, recent reviews, notes, and reminder effectiveness."""
    d = max(1, min(int(days), 30))
    qs = f"?days={d}" + (f"&date={urllib.parse.quote(date.strip())}" if date and date.strip() else "")
    return await _web_request("GET", f"/api/review/bundle{qs}", timeout=30.0)


@mcp.tool()
async def evoke_save_daily_review(
    review_date: str,
    summary_md: str = "",
    health_analysis: str = "",
    learning_analysis: str = "",
    output_analysis: str = "",
    suggestions: Optional[List[str]] = None,
    qa: Optional[List[Dict[str, Any]]] = None,
    next_first_step: str = "",
    next_core_task: str = "",
    day_mode: str = "normal",
) -> Dict[str, Any]:
    """Save AI-generated daily review analysis (health, learning, output, suggestions, and locked next 8m step) to Person Evoke."""
    payload = {
        "summary_md": summary_md,
        "health_analysis": health_analysis,
        "learning_analysis": learning_analysis,
        "output_analysis": output_analysis,
        "suggestions": suggestions or [],
        "qa": qa or [],
        "next_first_step": next_first_step,
        "next_core_task": next_core_task,
        "day_mode": day_mode,
        "source": "ai_mcp",
    }
    return await _web_request("PUT", f"/api/reviews/{urllib.parse.quote(review_date.strip())}", payload=payload)


@mcp.tool()
async def evoke_apply_review_plan(
    date: str = "",
    tasks: Optional[List[Dict[str, Any]]] = None,
    postpone_task_ids: Optional[List[int]] = None,
    recovery_mode: Optional[bool] = None,
    next_first_step: Optional[str] = None,
    next_core_task: Optional[str] = None,
    bedtime_alarm: Optional[str] = None,
    notes: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Apply review decisions in one batch: create/update priority tasks with 8m steps, postpone heavy tasks, toggle recovery mode, save notes, or set bedtime band alarm."""
    payload: Dict[str, Any] = {
        "date": date,
        "tasks": tasks or [],
        "postpone_task_ids": postpone_task_ids or [],
        "recovery_mode": recovery_mode,
        "next_first_step": next_first_step,
        "next_core_task": next_core_task,
        "bedtime_alarm": bedtime_alarm,
        "notes": notes or [],
    }
    return await _web_request("POST", "/api/review/apply-plan", payload=payload)


@mcp.tool()
async def evoke_upsert_goal(
    title: str,
    kind: str = "monthly",
    description: str = "",
    worst_case_warning: str = "",
    parent_id: Optional[int] = None,
    status: str = "active",
    target_date: str = "",
    progress_pct: int = 0,
    goal_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Create or update a goal/project (kind: long_term, yearly, monthly, experiment_30m)."""
    payload = {
        "kind": kind,
        "title": title,
        "description": description,
        "worst_case_warning": worst_case_warning,
        "parent_id": parent_id,
        "status": status,
        "target_date": target_date,
        "progress_pct": progress_pct,
    }
    if goal_id is not None:
        return await _web_request("PUT", f"/api/goals/{int(goal_id)}", payload=payload)
    return await _web_request("POST", "/api/goals", payload=payload)


@mcp.tool()
async def evoke_log_project_progress(
    project_id: int,
    title: str,
    progress_type: str = "internal_build",
    detail: str = "",
    release_url: str = "",
    log_date: str = "",
) -> Dict[str, Any]:
    """Log progress on a project, explicitly separating study_prep / internal_build vs public_release."""
    return await _web_request(
        "POST",
        f"/api/goals/{int(project_id)}/logs",
        payload={
            "progress_type": progress_type,
            "title": title,
            "detail": detail,
            "release_url": release_url,
            "log_date": log_date,
        },
    )


@mcp.tool()
async def evoke_save_note(
    title: str,
    content: str = "",
    tags: Optional[List[str]] = None,
    source: str = "external_ai",
    review_date: str = "",
    pinned: bool = False,
) -> Dict[str, Any]:
    """Save a thought note or insight (from review or external AI conversation) into Person Evoke notes."""
    return await _web_request(
        "POST",
        "/api/notes",
        payload={
            "title": title,
            "content": content,
            "tags": tags or [],
            "source": source,
            "review_date": review_date,
            "pinned": pinned,
        },
    )


@mcp.tool()
async def evoke_get_workouts(days: int = 7) -> Dict[str, Any]:
    """Get daily steps, calories, distance, standing hours, and workout sessions for the past N days."""
    d = max(1, min(int(days), 30))
    return await _web_request("GET", f"/api/health/workouts?days={d}")


@mcp.tool()
async def evoke_log_workout(
    sport_type: str = "running",
    duration_min: int = 30,
    title: str = "",
    calories: int = 0,
    distance_m: int = 0,
    steps: int = 0,
    avg_hr: Optional[int] = None,
    started_at: str = "",
    notes: str = "",
) -> Dict[str, Any]:
    """Log a workout session (sport_type: running/walking/cycling/strength/hiit/swimming/yoga/badminton/other)."""
    return await _web_request(
        "POST",
        "/api/health/workouts",
        payload={
            "sport_type": sport_type,
            "duration_min": int(duration_min),
            "title": title,
            "calories": int(calories),
            "distance_m": int(distance_m),
            "steps": int(steps),
            "avg_hr": avg_hr,
            "started_at": started_at,
            "source": "ai_mcp",
            "notes": notes,
        },
    )


@mcp.tool()
async def evoke_get_goals() -> Dict[str, Any]:
    """List all active goals/projects (long_term, yearly, monthly, experiment_30m) and input-vs-public-output balance."""
    return await _web_request("GET", "/api/goals")


@mcp.tool()
async def evoke_get_schedule(include_band: bool = False) -> Dict[str, Any]:
    """List schedules. Request live hardware alarms with include_band and check band_warning."""
    return await _web_request("GET", "/api/schedule?include_band=true" if include_band else "/api/schedule")


@mcp.tool()
async def evoke_update_schedule(kind: str, item_id: int, changes: Dict[str, Any]) -> Dict[str, Any]:
    """Change an existing routine or event by ID, preserving other fields. Never creates a second item."""
    from evoke.schemas.schedule import UnifiedScheduleReq

    if kind not in ("event", "recurring") or not changes or "kind" in changes:
        raise ValueError("Specify an existing event or recurring item and its changed fields")
    if changes.keys() - UnifiedScheduleReq.model_fields.keys():
        raise ValueError("Unknown schedule fields")
    current = await evoke_get_schedule()
    item = next((x for x in current["items"] if x["kind"] == kind and x["id"] == item_id), None)
    if item is None:
        raise ValueError("Schedule not found")
    payload = UnifiedScheduleReq.model_validate({**item, **changes}).model_dump()
    return await _web_request("PUT", f"/api/schedule/{kind}/{item_id}", payload=payload)


@mcp.tool()
async def evoke_upsert_schedule(
    title: str,
    kind: str = "recurring",
    time: str = "09:00",
    end_time: str = "",
    mode: str = "everyday",
    start_time: str = "",
    message: str = "",
    sync_alarm: bool = False,
    sync_calendar: bool = True,
    push_notify: bool = True,
    vibrate: bool = False,
    enabled: bool = True,
) -> Dict[str, Any]:
    """Create a recurring routine/alarm or one-off calendar event in Person Evoke (and optionally sync to Xiaomi Band hardware alarm/calendar)."""
    payload: Dict[str, Any] = {
        "kind": kind,
        "title": title,
        "time": time,
        "end_time": end_time,
        "mode": mode,
        "start_time": start_time,
        "message": message or title,
        "sync_alarm": sync_alarm,
        "sync_calendar": sync_calendar,
        "push_notify": push_notify,
        "vibrate": vibrate,
        "enabled": enabled,
    }
    return await _web_request("POST", "/api/schedule", payload=payload)


if __name__ == "__main__":
    mcp.run(transport="stdio")
