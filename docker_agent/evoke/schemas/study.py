from __future__ import annotations

from typing import Optional

from pydantic import BaseModel


class StudyTaskReq(BaseModel):
    title: str
    subject: str = "通用学习"
    planned_minutes: int = 45
    scheduled_time: str = ""
    deadline: str = ""
    strictness: str = "normal"
    status: str = "pending"
    project_id: Optional[int] = None
    priority_tier: str = "normal"
    task_kind: str = "general"
    first_step_8m: str = ""
    is_recovery: bool = False
    scheduled_date: str = ""


class FocusStartReq(BaseModel):
    task_id: Optional[int] = None
    title: str = "深度专注学习"
    planned_minutes: int = 45
    checkin_interval_min: int = 20
    grace_minutes: int = 3
    strictness: str = "normal"
    session_kind: str = "focus"
    project_id: Optional[int] = None
    deliverable: str = ""


class FocusStopReq(BaseModel):
    status: str = "completed"
    mark_task_completed: bool = False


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
    core_focus_target_min: Optional[int] = None
    bedtime_target: Optional[str] = None
    inactivity_nudge_min: Optional[int] = None
    overwork_alert_min: Optional[int] = None
    public_release_gap_days: Optional[int] = None
    auto_free_mode_enabled: Optional[bool] = None
    study_app_keywords: Optional[str] = None
    study_url_keywords: Optional[str] = None
    build_app_keywords: Optional[str] = None
    build_url_keywords: Optional[str] = None
