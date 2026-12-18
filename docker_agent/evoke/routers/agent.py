from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException

from evoke.config import BandConfigError
from evoke.db import db
from evoke.schemas.agent import AgentAlertReq, AgentCommandReq, SceneApplyReq
from evoke.services.agent_service import apply_scene, build_briefing_data, push_briefing, run_agent_command
from evoke.services.band_manager import alert_band
from evoke.services.study_service import format_focus_session
from evoke.utils import now_str

router = APIRouter()


@router.get("/api/agent/briefing")
async def get_agent_briefing() -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, **build_briefing_data(conn)}


@router.post("/api/agent/briefing/push")
async def push_agent_briefing() -> Dict[str, Any]:
    try:
        return await push_briefing()
    except BandConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/api/scenes/apply")
async def apply_scene_route(req: SceneApplyReq) -> Dict[str, Any]:
    return await apply_scene(req, push_rpk=True)


@router.post("/api/agent/command")
async def run_agent_command_route(req: AgentCommandReq) -> Dict[str, Any]:
    return await run_agent_command(req.text)


@router.get("/api/agent/overview")
async def agent_overview() -> Dict[str, Any]:
    with db.connect() as conn:
        cfg = db.get_monitor_config(conn)
        snap = conn.execute("SELECT * FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
        active_focus = conn.execute(
            "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        tasks = conn.execute(
            "SELECT * FROM study_tasks WHERE status != 'completed' ORDER BY id DESC LIMIT 20"
        ).fetchall()
        events = conn.execute(
            "SELECT * FROM calendar_events WHERE enabled = 1 ORDER BY start_time ASC LIMIT 20"
        ).fetchall()
        routines = conn.execute(
            "SELECT * FROM routines WHERE enabled = 1 ORDER BY time ASC LIMIT 20"
        ).fetchall()
        logs = conn.execute("SELECT * FROM action_logs ORDER BY id DESC LIMIT 20").fetchall()
        return {
            "ok": True,
            "local_time": now_str(),
            "monitor_config": cfg,
            "latest_snapshot": dict(snap) if snap else None,
            "active_focus": format_focus_session(active_focus),
            "pending_study_tasks": [dict(t) for t in tasks],
            "upcoming_calendar_events": [dict(e) for e in events],
            "active_routines": [dict(r) for r in routines],
            "recent_logs": [dict(l) for l in logs],
        }


@router.post("/api/agent/alert")
async def agent_alert(req: AgentAlertReq) -> Dict[str, Any]:
    try:
        return await alert_band(
            title=req.title,
            message=req.message,
            level=req.level,
            source=req.source or "agent",
            app_name=req.app_name or "Person Evoke",
        )
    except BandConfigError as exc:
        db.log_action(req.source or "agent", f"alert:{req.level}", "error", str(exc))
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        db.log_action(req.source or "agent", f"alert:{req.level}", "error", str(exc))
        raise HTTPException(status_code=502, detail=str(exc)) from exc
