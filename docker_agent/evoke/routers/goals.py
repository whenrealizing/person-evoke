from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter

from evoke.db import db
from evoke.schemas.goals import GoalReq, OneDayWizardReq, ProjectFeedbackReq, ProjectLogReq
from evoke.services.goal_service import (
    add_project_log,
    create_goal,
    delete_goal,
    get_goal_by_id,
    get_output_balance_status,
    list_goals,
    list_project_logs,
    record_log_feedback,
    run_one_day_wizard,
    update_goal,
)
from evoke.state import event_bus

router = APIRouter()


@router.get("/api/goals/output-balance")
async def get_output_balance(gap_days: int = 5) -> Dict[str, Any]:
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        gd = gap_days or int(cfg.get("public_release_gap_days", 5))
        return {"ok": True, **get_output_balance_status(conn, gap_days=gd)}


@router.get("/api/goals")
async def list_goals_route(kind: Optional[str] = None, status: Optional[str] = None) -> Dict[str, Any]:
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        goals = list_goals(conn, kind=kind, status=status)
        bal = get_output_balance_status(conn, gap_days=int(cfg.get("public_release_gap_days", 5)))
        return {"ok": True, "goals": goals, "output_balance": bal}


@router.post("/api/goals")
async def create_goal_route(req: GoalReq) -> Dict[str, Any]:
    with db.connect() as conn:
        goal = create_goal(conn, req)
    db.log_action("web", "goal_create", "ok", f"{goal['kind']}: {goal['title']}")
    event_bus.broadcast("workbench_update", {"reason": "goal_updated"})
    return {"ok": True, "goal": goal}


@router.post("/api/goals/wizard")
async def one_day_wizard_route(req: OneDayWizardReq) -> Dict[str, Any]:
    with db.connect() as conn:
        res = run_one_day_wizard(conn, req)
    db.log_action("web", "one_day_wizard", "ok", req.long_term_goal[:60])
    event_bus.broadcast("workbench_update", {"reason": "wizard_completed"})
    return {"ok": True, **res}


@router.get("/api/goals/{goal_id}")
async def get_goal_route(goal_id: int) -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, "goal": get_goal_by_id(conn, goal_id)}


@router.put("/api/goals/{goal_id}")
async def update_goal_route(goal_id: int, req: GoalReq) -> Dict[str, Any]:
    with db.connect() as conn:
        goal = update_goal(conn, goal_id, req)
    db.log_action("web", "goal_update", "ok", f"{goal_id}: {goal['title']}")
    event_bus.broadcast("workbench_update", {"reason": "goal_updated"})
    return {"ok": True, "goal": goal}


@router.delete("/api/goals/{goal_id}")
async def delete_goal_route(goal_id: int) -> Dict[str, Any]:
    with db.connect() as conn:
        delete_goal(conn, goal_id)
    event_bus.broadcast("workbench_update", {"reason": "goal_deleted"})
    return {"ok": True, "deleted_id": goal_id}


@router.get("/api/goals/{goal_id}/logs")
async def list_goal_logs_route(goal_id: int, limit: int = 40) -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, "logs": list_project_logs(conn, goal_id, limit=limit)}


@router.post("/api/goals/{goal_id}/logs")
async def add_goal_log_route(goal_id: int, req: ProjectLogReq) -> Dict[str, Any]:
    with db.connect() as conn:
        log_row = add_project_log(conn, goal_id, req)
    db.log_action("web", f"project_log:{log_row['progress_type']}", "ok", log_row["title"])
    event_bus.broadcast("workbench_update", {"reason": "project_log_added"})
    return {"ok": True, "log": log_row}


@router.put("/api/goals/logs/{log_id}/feedback")
async def record_feedback_route(log_id: int, req: ProjectFeedbackReq) -> Dict[str, Any]:
    with db.connect() as conn:
        log_row = record_log_feedback(conn, log_id, req.external_feedback)
    db.log_action("web", "release_feedback", "ok", f"log={log_id}")
    event_bus.broadcast("workbench_update", {"reason": "feedback_recorded"})
    return {"ok": True, "log": log_row}
