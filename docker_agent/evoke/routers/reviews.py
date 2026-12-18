from __future__ import annotations

import contextlib
import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Query

from evoke.db import db
from evoke.schemas.reviews import (
    ApplyPlanReq,
    DailyReviewSaveReq,
    FocusExperimentReq,
    DistractionChoiceReq,
    MicroStartReq,
    NoteConvertReq,
    NoteReq,
    RecoveryAcceptReq,
    WorkbenchModeReq,
)
from evoke.schemas.study import FocusStartReq
from evoke.services.band_manager import band_manager
from evoke.services.exceptions import DomainValidationError
from evoke.services.focus_experiments import change_experiment
from evoke.services.review_service import (
    TASK_DAY_SQL,
    apply_review_plan_async,
    build_review_bundle,
    compute_workbench_state,
    convert_note_to_project,
    create_note,
    delete_note,
    evaluate_pending_interventions,
    get_daily_review,
    get_intervention_stats,
    insights_overview,
    handle_distraction_choice,
    list_daily_reviews,
    list_notes,
    log_intervention,
    save_daily_review,
    update_note,
)
from evoke.services.study_service import start_study_focus
from evoke.state import app_state, event_bus
from evoke.utils import now_dt, parse_hhmm

router = APIRouter()


@router.get("/api/workbench")
async def get_workbench_route(date: str = "") -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, **compute_workbench_state(conn, date_str=date or None)}


@router.post("/api/workbench/mode")
async def set_workbench_mode_route(req: WorkbenchModeReq) -> Dict[str, Any]:
    mode = req.mode if req.mode in ("normal", "recovery") else "normal"
    target = (req.date or now_dt().strftime("%Y-%m-%d"))[:10]
    app_state.manual_day_mode[target] = mode
    event_bus.broadcast("workbench_update", {"reason": "mode_switched", "mode": mode})
    with db.connect() as conn:
        return {"ok": True, **compute_workbench_state(conn, date_str=target)}


@router.post("/api/workbench/micro-start")
async def workbench_micro_start(req: MicroStartReq) -> Dict[str, Any]:
    with db.connect() as conn:
        wb = compute_workbench_state(conn)
    top_task = None
    if req.task_id is not None:
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (req.task_id,)).fetchone()
            top_task = dict(row) if row else None
    if top_task is None and wb["top_tasks"]:
        top_task = wb["top_tasks"][0]

    step = (req.first_step or "").strip() or (top_task.get("first_step_8m") if top_task else "") or wb["suggested_micro_step"]
    title = (req.title or "").strip() or (top_task.get("title") if top_task else "") or "8 分钟起步"
    mins = max(1, min(30, int(req.minutes)))

    if req.enable_dnd and band_manager.connected:
        with contextlib.suppress(Exception):
            await band_manager.run(lambda b: b.set_dnd(True))

    with db.transaction() as conn:
        log_intervention(
            conn,
            trigger_type="micro_start",
            strategy="micro_8m",
            message=step,
            energy_score=wb["energy"]["energy_score"],
            energy_level=wb["energy"]["energy_level"],
            user_choice="micro_start",
        )

    res = await start_study_focus(
        FocusStartReq(
            task_id=top_task["id"] if top_task else None,
            title=f"8m起步·{title[:18]}",
            planned_minutes=mins,
            checkin_interval_min=0,
            grace_minutes=3,
            strictness="gentle",
            session_kind="micro_8m",
            project_id=top_task.get("project_id") if top_task else None,
            deliverable=step,
        ),
        push_rpk=True,
    )
    return {"ok": True, "step": step, **res}


@router.post("/api/workbench/recovery-accept")
async def workbench_recovery_accept(req: RecoveryAcceptReq) -> Dict[str, Any]:
    today = now_dt().strftime("%Y-%m-%d")
    tomorrow = (now_dt().date() + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    postponed = 0
    with db.transaction() as conn:
        cfg = db.get_monitor_config(conn)
        bedtime = (req.bedtime_alarm or str(cfg.get("bedtime_target", "23:30"))).strip()
        if req.postpone_heavy:
            cur = conn.execute(
                f"""
                UPDATE study_tasks AS st
                SET scheduled_date = ?, status = CASE WHEN status = 'overdue' THEN 'pending' ELSE status END
                WHERE status != 'completed' AND is_recovery = 0 AND {TASK_DAY_SQL}
                """,
                (tomorrow, today, today),
            )
            postponed = int(cur.rowcount or 0)
        has_rec = conn.execute(
            f"SELECT 1 FROM study_tasks AS st WHERE status != 'completed' AND is_recovery = 1 AND {TASK_DAY_SQL} LIMIT 1",
            (today, today),
        ).fetchone()
        if has_rec is None:
            conn.execute(
                """
                INSERT INTO study_tasks (
                    title, subject, planned_minutes, scheduled_time, deadline, strictness, status,
                    priority_tier, task_kind, first_step_8m, is_recovery, scheduled_date, created_at
                ) VALUES ('15 分钟轻量记录与散步恢复', '恢复保底', 15, '', '', 'gentle', 'pending', 'core', 'general', '写下 3 句今天的状态与想法即可', 1, ?, ?)
                """,
                (today, now_dt().strftime("%Y-%m-%d %H:%M:%S")),
            )
    app_state.manual_day_mode[today] = "recovery"
    alarm_res = None
    with contextlib.suppress(Exception):
        bh, bm, _ = parse_hhmm(bedtime)
        if band_manager.connected:
            alarm_res = await band_manager.run(lambda b: b.add_alarm(hour=bh, minute=bm, label="保底早睡提醒", mode="once", enabled=True))
    db.log_action("web", "recovery_accept", "ok", f"postponed={postponed} bedtime={bedtime}")
    event_bus.broadcast("workbench_update", {"reason": "recovery_accepted"})
    return {"ok": True, "postponed_count": postponed, "bedtime_alarm": bedtime, "alarm_result": alarm_res}


@router.post("/api/workbench/distraction-choice")
async def workbench_distraction_choice(req: DistractionChoiceReq) -> Dict[str, Any]:
    return await handle_distraction_choice(
        choice=req.choice,
        app_or_domain=req.app_or_domain,
        note=req.note,
        intervention_id=req.intervention_id,
    )


@router.post("/api/insights/experiments")
def set_focus_experiment(req: FocusExperimentReq):
    with db.transaction() as conn:
        return change_experiment(conn, req.metric, req.action)


@router.get("/api/insights/overview")
def get_insights_overview(date: Optional[datetime.date] = None, days: int = Query(7, ge=1, le=30)):
    with db.connect() as conn:
        return {"ok": True, **insights_overview(conn, date, days)}


@router.get("/api/review/bundle")
async def get_review_bundle_route(date: str = "", days: int = 7) -> Dict[str, Any]:
    with db.connect() as conn:
        evaluate_pending_interventions(conn)
        return {"ok": True, **build_review_bundle(conn, date_str=date or None, days=days)}


@router.get("/api/reviews")
async def list_reviews_route(limit: int = 30) -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, "reviews": list_daily_reviews(conn, limit=limit)}


@router.get("/api/reviews/{review_date}")
async def get_review_route(review_date: str) -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, "review": get_daily_review(conn, review_date)}


@router.put("/api/reviews/{review_date}")
async def save_review_route(review_date: str, req: DailyReviewSaveReq) -> Dict[str, Any]:
    with db.connect() as conn:
        rev = save_daily_review(conn, review_date, req)
    db.log_action("web", "review_save", "ok", f"{review_date} source={req.source}")
    return {"ok": True, "review": rev}


@router.post("/api/review/apply-plan")
async def apply_review_plan_route(req: ApplyPlanReq) -> Dict[str, Any]:
    res = await apply_review_plan_async(req)
    db.log_action("web", "review_apply_plan", "ok", f"date={res['date']} tasks={len(res['created_tasks'])+len(res['updated_tasks'])}")
    return res


@router.get("/api/notes")
async def list_notes_route(limit: int = 40, tag: str = "") -> Dict[str, Any]:
    with db.connect() as conn:
        return {"ok": True, "notes": list_notes(conn, limit=limit, tag=tag)}


@router.post("/api/notes")
async def create_note_route(req: NoteReq) -> Dict[str, Any]:
    with db.connect() as conn:
        note = create_note(conn, req)
    db.log_action("web", "note_create", "ok", note["title"][:60])
    event_bus.broadcast("workbench_update", {"reason": "note_created"})
    return {"ok": True, "note": note}


@router.put("/api/notes/{note_id}")
async def update_note_route(note_id: int, req: NoteReq) -> Dict[str, Any]:
    with db.connect() as conn:
        note = update_note(conn, note_id, req)
    return {"ok": True, "note": note}


@router.delete("/api/notes/{note_id}")
async def delete_note_route(note_id: int) -> Dict[str, Any]:
    with db.connect() as conn:
        delete_note(conn, note_id)
    return {"ok": True, "deleted_id": note_id}


@router.post("/api/notes/{note_id}/convert-project")
async def convert_note_route(note_id: int, req: NoteConvertReq) -> Dict[str, Any]:
    with db.connect() as conn:
        res = convert_note_to_project(conn, note_id, kind=req.kind)
    event_bus.broadcast("workbench_update", {"reason": "note_converted"})
    return res


@router.get("/api/interventions/stats")
async def intervention_stats_route(days: int = 30) -> Dict[str, Any]:
    with db.connect() as conn:
        evaluate_pending_interventions(conn)
        return {"ok": True, **get_intervention_stats(conn, days=days)}
