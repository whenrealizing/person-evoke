from __future__ import annotations

import json
from typing import Any, Dict

from fastapi import APIRouter

from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.routers._common import run_band_op
from evoke.schemas.band import HealthConfigReq
from evoke.services.exceptions import DomainNotFoundError
from evoke.services.health_service import (
    delete_workout,
    get_daily_rhythm_correlation,
    get_health_overview,
    get_workout_overview,
)
from evoke.state import event_bus

router = APIRouter()


@router.get("/api/health/metrics")
async def get_health_metrics(days: int = 7, limit: int = 200) -> Dict[str, Any]:
    with db.connect() as conn:
        ov = get_health_overview(conn, days=days, limit=limit)
        return {"ok": True, **ov}


@router.get("/api/health/workouts")
async def get_health_workouts(days: int = 7) -> Dict[str, Any]:
    with db.connect() as conn:
        ov = get_workout_overview(conn, days=days)
        return {"ok": True, **ov}


@router.delete("/api/health/workouts/{workout_id}")
async def delete_health_workout(workout_id: int) -> Dict[str, Any]:
    with db.connect() as conn:
        ok = delete_workout(conn, workout_id)
    if not ok:
        raise DomainNotFoundError(f"Workout {workout_id} not found")
    event_bus.broadcast("health_synced", {"deleted_workout_id": workout_id})
    return {"ok": True, "deleted_id": workout_id}


@router.get("/api/insights/rhythm")
async def get_insights_rhythm(date: str = "") -> Dict[str, Any]:
    with db.connect() as conn:
        res = get_daily_rhythm_correlation(conn, date_str=date or None)
        return {"ok": True, **res}


@router.get("/api/band/health/config")
async def get_band_health_config() -> Dict[str, Any]:
    cfg = await run_band_op("get_health_config", lambda band: band.get_health_config())
    return {"ok": True, "config": cfg}


@router.put("/api/band/health/config")
async def set_band_health_config(req: HealthConfigReq) -> Dict[str, Any]:
    async def _apply(band: MiBandV2Session) -> Dict[str, Any]:
        if (
            req.spo2_mode is not None
            or req.spo2_alarm_low_enabled is not None
            or req.spo2_alarm_low_threshold is not None
        ):
            cur_sp = await band.get_spo2_config()
            await band.set_spo2_config(
                mode=cur_sp["mode"] if req.spo2_mode is None else req.spo2_mode,
                alarm_low_enabled=req.spo2_alarm_low_enabled,
                alarm_low_threshold=req.spo2_alarm_low_threshold,
            )
        if req.stress_all_day is not None or req.stress_relax_reminder is not None:
            cur_st = await band.get_stress_config()
            await band.set_stress_config(
                all_day_tracking=cur_st["all_day_tracking"] if req.stress_all_day is None else req.stress_all_day,
                relax_reminder_enabled=req.stress_relax_reminder,
            )
        if any(
            v is not None
            for v in (
                req.hr_enabled,
                req.hr_interval,
                req.hr_advanced_sleep,
                req.hr_alarm_high_enabled,
                req.hr_alarm_high_threshold,
                req.hr_alarm_low_enabled,
                req.hr_alarm_low_threshold,
            )
        ):
            await band.set_heart_rate_config(
                enabled=req.hr_enabled,
                interval=req.hr_interval,
                advanced_sleep_monitoring=req.hr_advanced_sleep,
                alarm_high_enabled=req.hr_alarm_high_enabled,
                alarm_high_threshold=req.hr_alarm_high_threshold,
                alarm_low_enabled=req.hr_alarm_low_enabled,
                alarm_low_threshold=req.hr_alarm_low_threshold,
            )
        return await band.get_health_config()

    cfg = await run_band_op("set_health_config", _apply)
    db.log_action("web", "set_health_config", "ok", json.dumps(cfg, ensure_ascii=False))
    return {"ok": True, "config": cfg}
