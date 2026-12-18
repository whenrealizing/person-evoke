from __future__ import annotations

import json
from typing import Any, Dict

from fastapi import APIRouter

from evoke.db import db
from evoke.miwear import MiBandV2Session
from evoke.routers._common import run_band_op
from evoke.schemas.band import HealthConfigReq, WorkoutCreateReq
from evoke.services.exceptions import DomainNotFoundError
from evoke.services.health_service import (
    create_workout,
    delete_workout,
    get_daily_rhythm_correlation,
    get_health_overview,
    get_workout_overview,
    save_synced_health_data,
)
from evoke.state import event_bus

router = APIRouter()


@router.post("/api/band/health/sync")
async def band_health_sync(include_past: bool = True, max_files: int = 24) -> Dict[str, Any]:
    sync_res = await run_band_op(
        "health_sync",
        lambda band: band.sync_health_files(
            include_past=include_past,
            max_files=max(1, min(int(max_files), 60)),
            keep_on_device=True,
        ),
    )
    with db.connect() as conn:
        saved = save_synced_health_data(conn, sync_res)
        ov = get_health_overview(conn, days=7, limit=200)
    event_bus.broadcast("health_synced", {"saved": saved, "overview": ov})
    db.log_action(
        "web",
        "health_sync",
        "ok",
        f"files={sync_res.get('files_fetched')}/{sync_res.get('files_discovered')} "
        f"daily={len(sync_res.get('daily_samples') or [])} "
        f"manual={len(sync_res.get('manual_samples') or [])} "
        f"sleep={len(sync_res.get('sleep_sessions') or [])}",
    )
    return {
        "ok": True,
        "sync": {
            "files_discovered": sync_res.get("files_discovered"),
            "files_selected": sync_res.get("files_selected"),
            "files_fetched": sync_res.get("files_fetched"),
            "daily_count": len(sync_res.get("daily_samples") or []),
            "manual_count": len(sync_res.get("manual_samples") or []),
            "sleep_count": len(sync_res.get("sleep_sessions") or []),
            "parse_errors": sync_res.get("parse_errors") or [],
            "latest": sync_res.get("latest"),
        },
        "saved": saved,
        "overview": ov,
    }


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


@router.post("/api/health/workouts")
async def create_health_workout(req: WorkoutCreateReq) -> Dict[str, Any]:
    with db.connect() as conn:
        w = create_workout(
            conn,
            started_at=req.started_at,
            ended_at=req.ended_at,
            duration_min=req.duration_min,
            sport_type=req.sport_type,
            title=req.title,
            calories=req.calories,
            distance_m=req.distance_m,
            steps=req.steps,
            avg_hr=req.avg_hr,
            max_hr=req.max_hr,
            source=req.source,
            notes=req.notes,
        )
    db.log_action(req.source or "web", "workout_create", "ok", f"{w['title']} {w['duration_min']}m")
    event_bus.broadcast("health_synced", {"workout": w})
    return {"ok": True, "workout": w}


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
