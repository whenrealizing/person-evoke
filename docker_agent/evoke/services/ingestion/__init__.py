"""One command handler shared by HTTP, scheduled jobs and device callbacks."""
from typing import Literal, assert_never

from evoke.db import db
from evoke.schemas import ingestion as commands
from evoke.utils import now_dt
from evoke.services.weather_service import auto_locate_weather, sync_weather_to_band

from . import band, external, host, schedule
from .host import read_router_mac
from .schedule import sync_calendar

__all__ = ["execute", "read_router_mac", "sync_calendar"]


async def execute(
    command: commands.IngestCommand, *,
    origin: Literal["web", "agent_supervisor", "agent_cmd", "band_weather_req"] = "web",
) -> dict:
    automatic = origin == "agent_supervisor"
    match command:
        case commands.Mac():
            with db.connect() as conn:
                cfg = db.get_monitor_config(conn)
            sample = await host.collect_mac(now_dt(), cfg)
            if sample is None:
                return {"app": None, "changed": False, "title_changed": False}
            return {"app": sample.app, "changed": sample.changed, "title_changed": sample.title_changed}
        case commands.Snapshot():
            return await band.collect_snapshot(wait=command.wait, monitor=command.monitor, automatic=automatic)
        case commands.BandState():
            return await band.sync_all(command.wait)
        case commands.HealthFiles():
            return await band.sync_files(
                include_past=command.include_past, max_files=command.max_files, automatic=automatic,
            )
        case commands.Apple():
            return await host.refresh_apple()
        case commands.Events():
            return external.ingest_events(command)
        case commands.Workout():
            return external.record_workout(command)
        case commands.Weather():
            return await sync_weather_to_band(city=command.city, lat=command.lat, lon=command.lon, source=origin)
        case commands.LocateWeather():
            return await auto_locate_weather()
        case commands.Calendar():
            imported = schedule.import_calendar(command)
            sync = await schedule.sync_calendar() if command.sync_to_band else None
            return {"imported": imported, "sync_result": sync}
        case commands.Schedule():
            return schedule.import_schedule(command)
        case commands.Alarms():
            return await schedule.import_alarms(command)
        case _:
            assert_never(command)
