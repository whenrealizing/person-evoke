from __future__ import annotations

import asyncio
import json
from typing import Any, AsyncIterator, Dict, Optional

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from sse_starlette.sse import EventSourceResponse

from evoke.bridge_client import BridgeClient
from evoke.config import STATIC_DIR, get_settings
from evoke.db import db
from evoke.services.band_manager import band_manager
from evoke.state import app_state, event_bus
from evoke.utils import now_str

router = APIRouter()


@router.get("/")
@router.get("/today")
@router.get("/goals")
@router.get("/schedule")
@router.get("/insights")
@router.get("/insights/{sub}")
@router.get("/reviews")
@router.get("/settings")
def index(sub: Optional[str] = None) -> HTMLResponse:
    shell = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    views = STATIC_DIR / "views"
    panels = "".join(
        (views / f"{name}.html").read_text(encoding="utf-8")
        for name in ("today", "goals", "schedule", "insights", "reviews", "settings")
    )
    modals = (views / "modals.html").read_text(encoding="utf-8")
    return HTMLResponse(shell.replace("<!-- views -->", panels).replace("<!-- modals -->", modals))


@router.get("/api/health")
async def health() -> Dict[str, Any]:
    bridge_ok = False
    bridge_err = None
    try:
        async with BridgeClient() as client:
            pong = await client.ping()
            bridge_ok = bool(pong.get("ok"))
    except Exception as exc:
        bridge_err = str(exc)

    with db.connect() as conn:
        routine_count = conn.execute("SELECT COUNT(*) FROM routines").fetchone()[0]
        calendar_count = conn.execute("SELECT COUNT(*) FROM calendar_events WHERE enabled = 1").fetchone()[0]
        task_pending = conn.execute(
            "SELECT COUNT(*) FROM study_tasks WHERE status IN ('pending', 'active', 'overdue')"
        ).fetchone()[0]
        active_focus = conn.execute(
            "SELECT id, title, ends_at FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
        ).fetchone()

    settings = get_settings()
    return {
        "ok": True,
        "db_ok": True,
        "bridge_ok": bridge_ok,
        "bridge_error": bridge_err,
        "band_connected": band_manager.connected,
        "band_last_connected_at": band_manager.last_connected_at,
        "band_last_error": band_manager.last_error,
        "band_uuid": settings.band_uuid,
        "auth_configured": bool(settings.band_auth_key),
        "local_time": now_str(),
        "routine_count": routine_count,
        "calendar_count": calendar_count,
        "study_pending_count": task_pending,
        "active_focus": dict(active_focus) if active_focus else None,
    }


@router.get("/api/events")
async def sse_events() -> EventSourceResponse:
    q = event_bus.subscribe()

    async def _gen() -> AsyncIterator[Dict[str, str]]:
        try:
            init_payload = {
                "band_connected": band_manager.connected,
                "current_mac_app": app_state.current_mac_app,
                "recent_band_events": list(app_state.recent_band_events)[:10],
            }
            yield {"event": "connected", "data": json.dumps(init_payload, ensure_ascii=False)}
            while True:
                event_type, payload = await q.get()
                yield {"event": event_type, "data": payload}
        except asyncio.CancelledError:
            raise
        finally:
            event_bus.unsubscribe(q)

    return EventSourceResponse(_gen(), ping=25)


@router.get("/api/logs")
async def get_logs(limit: int = 40, source: Optional[str] = None) -> Dict[str, Any]:
    with db.connect() as conn:
        lim = max(1, min(limit, 200))
        if source and source.strip() and source.strip() != "all":
            rows = conn.execute(
                "SELECT * FROM action_logs WHERE source = ? ORDER BY id DESC LIMIT ?",
                (source.strip(), lim),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM action_logs ORDER BY id DESC LIMIT ?", (lim,)).fetchall()
        return {"ok": True, "logs": [dict(r) for r in rows]}


@router.get("/api/mcp-config")
async def mcp_config() -> Dict[str, Any]:
    project_dir = get_settings().project_dir.rstrip("/")
    return {
        "ok": True,
        "config": {
            "mcpServers": {
                "person-evoke-band": {
                    "command": "docker",
                    "args": [
                        "run",
                        "--rm",
                        "-i",
                        "--add-host=host.docker.internal:host-gateway",
                        "--env-file",
                        f"{project_dir}/.env",
                        "-e",
                        f"BRIDGE_TOKEN=替换为_{project_dir}/.bridge_token_中的值",
                        "-v",
                        f"{project_dir}/data:/app/data",
                        "--entrypoint",
                        "python3",
                        "person-evoke:latest",
                        "/app/mcp_server.py",
                    ],
                }
            }
        },
    }
