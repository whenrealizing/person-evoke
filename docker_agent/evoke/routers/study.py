from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

from fastapi import APIRouter, HTTPException

from evoke.services import activity_queries
from evoke.db import db
from evoke.schemas.study import FocusStartReq, FocusStopReq, MonitorConfigReq, StudyTaskReq
from evoke.services.study_service import (
    complete_active_checkin,
    format_focus_session,
    push_focus_music_hud,
    start_study_focus,
    stop_study_focus,
)
from evoke.state import event_bus
from evoke.utils import normalize_dt_str, now_str, parse_hhmm

router = APIRouter()


@router.get("/api/monitor/config")
async def get_monitor_config() -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, "config": db.get_monitor_config(conn)}


@router.put("/api/monitor/config")
async def update_monitor_config(req: MonitorConfigReq) -> Dict[str, Any]:
    updates = req.model_dump(exclude_none=True)
    for field in ("active_hours_start", "active_hours_end", "bedtime_target"):
        if field in updates:
            try:
                _, _, updates[field] = parse_hhmm(str(updates[field]))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
    with db.connect() as conn:
        cfg = db.save_monitor_config(conn, updates)
    db.log_action("web", "monitor_config", "ok", json.dumps(cfg, ensure_ascii=False))
    return {"ok": True, "config": cfg}


@router.get("/api/monitor/snapshots")
async def list_monitor_snapshots(limit: int = 48) -> Dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM health_snapshots ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)
        ).fetchall()
        return {"ok": True, "snapshots": [dict(r) for r in rows]}


@router.get("/api/study/tasks")
async def list_study_tasks() -> Dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT st.*, gp.title AS project_title, gp.kind AS project_kind
            FROM study_tasks st
            LEFT JOIN goals_projects gp ON gp.id = st.project_id
            ORDER BY
                CASE st.status WHEN 'overdue' THEN 0 WHEN 'active' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END,
                CASE st.priority_tier WHEN 'core' THEN 0 WHEN 'secondary' THEN 1 ELSE 2 END,
                st.id DESC
            """
        ).fetchall()
        return {"ok": True, "tasks": [dict(r) for r in rows]}


@router.post("/api/study/tasks")
async def create_study_task(req: StudyTaskReq) -> Dict[str, Any]:
    try:
        sched_s = normalize_dt_str(req.scheduled_time, allow_empty=True)
        dl_s = normalize_dt_str(req.deadline, allow_empty=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    tier = req.priority_tier if req.priority_tier in ("core", "secondary", "normal") else "normal"
    tkind = req.task_kind if req.task_kind in ("build", "study", "general") else "general"
    with db.transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO study_tasks (
                title, subject, planned_minutes, scheduled_time, deadline, strictness, status,
                project_id, priority_tier, task_kind, first_step_8m, is_recovery, scheduled_date, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                req.title.strip() or "学习任务",
                req.subject.strip() or "通用学习",
                max(5, int(req.planned_minutes)),
                sched_s,
                dl_s,
                req.strictness if req.strictness in ("gentle", "normal", "strict") else "normal",
                req.status if req.status in ("pending", "active", "completed", "overdue") else "pending",
                req.project_id,
                tier,
                tkind,
                req.first_step_8m.strip(),
                1 if req.is_recovery else 0,
                (req.scheduled_date or "").strip()[:10],
                now_str(),
            ),
        )
        row = conn.execute(
            "SELECT st.*, gp.title AS project_title FROM study_tasks st LEFT JOIN goals_projects gp ON gp.id = st.project_id WHERE st.id = ?",
            (cur.lastrowid,),
        ).fetchone()
    event_bus.broadcast("workbench_update", {"reason": "task_created"})
    return {"ok": True, "task": dict(row)}


@router.put("/api/study/tasks/{task_id}")
async def update_study_task(task_id: int, req: StudyTaskReq) -> Dict[str, Any]:
    try:
        sched_s = normalize_dt_str(req.scheduled_time, allow_empty=True)
        dl_s = normalize_dt_str(req.deadline, allow_empty=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    status = req.status if req.status in ("pending", "active", "completed", "overdue") else "pending"
    completed_at = now_str() if status == "completed" else ""
    tier = req.priority_tier if req.priority_tier in ("core", "secondary", "normal") else "normal"
    tkind = req.task_kind if req.task_kind in ("build", "study", "general") else "general"
    with db.transaction() as conn:
        conn.execute(
            """
            UPDATE study_tasks
            SET title = ?, subject = ?, planned_minutes = ?, scheduled_time = ?, deadline = ?,
                strictness = ?, status = ?, completed_at = ?,
                project_id = ?, priority_tier = ?, task_kind = ?, first_step_8m = ?,
                is_recovery = ?, scheduled_date = ?,
                overdue_alerted = CASE WHEN ? IN ('pending', 'active') THEN 0 ELSE overdue_alerted END
            WHERE id = ?
            """,
            (
                req.title.strip() or "学习任务",
                req.subject.strip() or "通用学习",
                max(5, int(req.planned_minutes)),
                sched_s,
                dl_s,
                req.strictness if req.strictness in ("gentle", "normal", "strict") else "normal",
                status,
                completed_at,
                req.project_id,
                tier,
                tkind,
                req.first_step_8m.strip(),
                1 if req.is_recovery else 0,
                (req.scheduled_date or "").strip()[:10],
                status,
                task_id,
            ),
        )
        row = conn.execute(
            "SELECT st.*, gp.title AS project_title FROM study_tasks st LEFT JOIN goals_projects gp ON gp.id = st.project_id WHERE st.id = ?",
            (task_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="学习任务不存在")
    event_bus.broadcast("workbench_update", {"reason": "task_updated"})
    return {"ok": True, "task": dict(row)}


@router.delete("/api/study/tasks/{task_id}")
async def delete_study_task(task_id: int) -> Dict[str, Any]:
    with db.transaction() as conn:
        conn.execute("DELETE FROM study_tasks WHERE id = ?", (task_id,))
    event_bus.broadcast("workbench_update", {"reason": "task_deleted"})
    return {"ok": True, "deleted_id": task_id}


@router.get("/api/study/focus")
async def get_study_focus() -> Dict[str, Any]:
    with db.connect() as conn:
        active = conn.execute(
            "SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        history = conn.execute("SELECT * FROM focus_sessions ORDER BY id DESC LIMIT 15").fetchall()
        return {
            "ok": True,
            "active": format_focus_session(active),
            "history": [format_focus_session(r) for r in history],
        }


@router.post("/api/study/focus/start")
async def start_study_focus_route(req: FocusStartReq) -> Dict[str, Any]:
    return await start_study_focus(req, push_rpk=True)


@router.post("/api/study/focus/checkin")
async def checkin_study_focus() -> Dict[str, Any]:
    fmt = await complete_active_checkin(source="web")
    if fmt is None:
        raise HTTPException(status_code=404, detail="当前没有进行中的专注监督会话")
    asyncio.create_task(push_focus_music_hud())
    return {"ok": True, "session": fmt}


@router.post("/api/study/focus/stop")
async def stop_study_focus_route(req: FocusStopReq) -> Dict[str, Any]:
    return await stop_study_focus(req, push_rpk=True)


@router.get("/api/activity/summary")
async def activity_summary() -> Dict[str, Any]:
    return activity_queries.activity_summary()
