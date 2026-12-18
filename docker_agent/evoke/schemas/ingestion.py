"""Commands accepted by the platform. The caller cannot set the trigger origin."""
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from .context import IngestEventItem
from .schedule import BatchTextReq


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Snapshot(Command):
    kind: Literal["snapshot"] = "snapshot"
    wait: float = Field(18, ge=0, le=60)
    monitor: bool = False


class BandState(Command):
    kind: Literal["band_state"] = "band_state"
    wait: float = Field(18, ge=0, le=60)


class HealthFiles(Command):
    kind: Literal["health_files"] = "health_files"
    include_past: bool = True
    max_files: int = Field(24, ge=1, le=60)


class Apple(Command):
    kind: Literal["apple"] = "apple"


class Device(Command):
    device_id: str = Field(min_length=1)
    name: str = ""
    device_type: str = "other"
    platform: str = ""
    status: str = "online"
    location_label: str = ""
    router_mac: str = ""
    battery_percent: int | None = Field(None, ge=0, le=100)
    meta: dict | None = None


class Mac(Command):
    kind: Literal["mac"] = "mac"


class Events(Command):
    kind: Literal["events"] = "events"
    device: Device | None = None
    events: list[IngestEventItem]


class Workout(Command):
    kind: Literal["workout"] = "workout"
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


class Weather(Command):
    kind: Literal["weather"] = "weather"
    city: Optional[str] = None
    lat: Optional[float] = None
    lon: Optional[float] = None


class LocateWeather(Command):
    kind: Literal["weather_location"] = "weather_location"


class Calendar(Command):
    kind: Literal["calendar"] = "calendar"
    content: str
    sync_to_band: bool = True


class Schedule(Command):
    kind: Literal["schedule"] = "schedule"
    content: str
    replace_existing: bool = False
    sync_calendar: bool = True
    sync_alarm: bool = False
    push_notify: bool = True
    vibrate: bool = False


class Alarms(BatchTextReq, Command):
    kind: Literal["alarms"] = "alarms"


IngestCommand = Annotated[
    Mac | Snapshot | BandState | HealthFiles | Apple | Events | Workout | Weather |
    LocateWeather | Calendar | Schedule | Alarms,
    Field(discriminator="kind"),
]
