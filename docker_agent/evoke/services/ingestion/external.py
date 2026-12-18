from evoke.db import db
from evoke.schemas.ingestion import Events, Workout
from evoke.services.health_service import create_workout
from evoke.services.telemetry_storage import upsert_device_row, write_event
from evoke.state import event_bus


def ingest_events(req: Events) -> dict:
    with db.transaction() as conn:
        if req.device:
            device = req.device.model_dump()
            device["name"] = device["name"] or device["device_id"]
            upsert_device_row(conn, **device)
        inserted = sum(write_event(conn, event) for event in req.events)
    total = len(req.events)
    return {"ok": True, "inserted": inserted, "skipped": total - inserted, "total": total}


def record_workout(req: Workout) -> dict:
    with db.transaction() as conn:
        w = create_workout(conn, **req.model_dump(exclude={"kind"}))
    db.log_action(req.source or "web", "workout_create", "ok", f"{w['title']} {w['duration_min']}m")
    event_bus.broadcast("health_synced", {"workout": w})
    return {"ok": True, "workout": w}
