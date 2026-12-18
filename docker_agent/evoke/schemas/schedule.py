from __future__ import annotations

from pydantic import BaseModel


class CalendarEventReq(BaseModel):
    title: str
    description: str = ""
    location: str = ""
    start_time: str
    end_time: str
    all_day: bool = False
    notify_minutes_before: int = 10
    enabled: bool = True


class BatchTextReq(BaseModel):
    content: str
    replace_existing: bool = False


class RoutineReq(BaseModel):
    time: str
    title: str
    message: str = ""
    mode: str = "everyday"
    vibrate: bool = False
    enabled: bool = True


class UnifiedScheduleReq(BaseModel):
    kind: str = "recurring"
    title: str = "日程"
    message: str = ""
    location: str = ""
    time: str = ""
    end_time: str = ""
    mode: str = "everyday"
    week_days: int = 0
    start_time: str = ""
    event_end_time: str = ""
    date: str = ""
    all_day: bool = False
    notify_minutes_before: int = 5
    sync_calendar: bool = True
    sync_alarm: bool = False
    push_notify: bool = True
    vibrate: bool = False
    enabled: bool = True


class UnifiedBatchReq(BaseModel):
    content: str
    replace_existing: bool = False
    sync_calendar: bool = True
    sync_alarm: bool = False
    push_notify: bool = True
    vibrate: bool = False


class IcsImportReq(BaseModel):
    content: str
    sync_to_band: bool = True
