from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import BaseModel

from evoke.config import RPK_APP_ID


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


class SedentaryReq(BaseModel):
    on: bool
    start_time: str = "09:00"
    end_time: str = "18:30"
    no_disturb_lunch: bool = True
    lunch_start: str = "12:00"
    lunch_end: str = "14:00"
    stretch_guide: Optional[int] = None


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


class RpkInstallReq(BaseModel):
    base64_rpk: Optional[str] = None


class RpkSendReq(BaseModel):
    app_id: str = RPK_APP_ID
    payload: Optional[Dict[str, Any]] = None
    sync_state: bool = True
    launch: bool = True
    sync_connected: bool = True


class WorkoutCreateReq(BaseModel):
    started_at: str = ""
    ended_at: str = ""
    duration_min: int = 30
    sport_type: str = "running"
    title: str = ""
    calories: int = 0
    distance_m: int = 0
    steps: int = 0
    avg_hr: Optional[int] = None
    max_hr: Optional[int] = None
    source: str = "ai_mcp"
    notes: str = ""
