from __future__ import annotations

import datetime
import json
import sqlite3
from typing import Any, Dict, List, Optional

from evoke.schemas.goals import GoalReq, OneDayWizardReq, ProjectLogReq
from evoke.services.exceptions import DomainNotFoundError, DomainValidationError
from evoke.utils import now_dt, now_str

VALID_GOAL_KINDS = ("long_term", "yearly", "monthly", "experiment_30m")
VALID_GOAL_STATUSES = ("active", "paused", "completed", "archived")
VALID_PROGRESS_TYPES = ("study_prep", "internal_build", "public_release")


def _format_goal_row(row: sqlite3.Row) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["meta"] = json.loads(d.pop("meta_json", "{}") or "{}")
    except Exception:
        d["meta"] = {}
    return d


def list_goals(
    conn: sqlite3.Connection,
    kind: Optional[str] = None,
    status: Optional[str] = None,
) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM goals_projects WHERE 1=1"
    params: List[Any] = []
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if status:
        sql += " AND status = ?"
        params.append(status)
    sql += " ORDER BY CASE kind WHEN 'long_term' THEN 0 WHEN 'yearly' THEN 1 WHEN 'monthly' THEN 2 ELSE 3 END, CASE status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 WHEN 'completed' THEN 2 ELSE 3 END, id DESC"
    rows = conn.execute(sql, params).fetchall()

    log_stats = conn.execute(
        """
        SELECT project_id,
               SUM(CASE WHEN progress_type IN ('study_prep', 'internal_build') THEN 1 ELSE 0 END) AS internal_count,
               SUM(CASE WHEN progress_type = 'study_prep' THEN 1 ELSE 0 END) AS study_prep_count,
               SUM(CASE WHEN progress_type = 'internal_build' THEN 1 ELSE 0 END) AS internal_build_count,
               SUM(CASE WHEN progress_type = 'public_release' THEN 1 ELSE 0 END) AS public_count,
               MAX(log_date) AS last_log_date
        FROM project_logs
        GROUP BY project_id
        """
    ).fetchall()
    stats_map = {int(r["project_id"]): dict(r) for r in log_stats}

    task_stats = conn.execute(
        """
        SELECT project_id,
               COUNT(*) AS total_tasks,
               SUM(CASE WHEN status != 'completed' THEN 1 ELSE 0 END) AS pending_tasks
        FROM study_tasks
        WHERE project_id IS NOT NULL
        GROUP BY project_id
        """
    ).fetchall()
    task_map = {int(r["project_id"]): dict(r) for r in task_stats}

    out: List[Dict[str, Any]] = []
    for r in rows:
        item = _format_goal_row(r)
        gid = int(item["id"])
        st = stats_map.get(gid) or {}
        ts = task_map.get(gid) or {}
        item["study_prep_count"] = int(st.get("study_prep_count") or 0)
        item["internal_build_count"] = int(st.get("internal_build_count") or 0)
        item["internal_count"] = int(st.get("internal_count") or 0)
        item["public_count"] = int(st.get("public_count") or 0)
        item["last_log_date"] = str(st.get("last_log_date") or "")
        item["linked_tasks_count"] = int(ts.get("total_tasks") or 0)
        item["pending_tasks_count"] = int(ts.get("pending_tasks") or 0)
        out.append(item)
    return out


def get_goal_by_id(conn: sqlite3.Connection, goal_id: int) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM goals_projects WHERE id = ?", (goal_id,)).fetchone()
    if row is None:
        raise DomainNotFoundError("目标或项目不存在")
    item = _format_goal_row(row)
    logs = conn.execute(
        "SELECT * FROM project_logs WHERE project_id = ? ORDER BY log_date DESC, id DESC LIMIT 30",
        (goal_id,),
    ).fetchall()
    item["logs"] = [dict(l) for l in logs]
    item["internal_count"] = sum(
        1 for l in item["logs"] if l["progress_type"] in ("study_prep", "internal_build")
    )
    item["public_count"] = sum(1 for l in item["logs"] if l["progress_type"] == "public_release")
    return item


def create_goal(conn: sqlite3.Connection, req: GoalReq) -> Dict[str, Any]:
    kind = req.kind if req.kind in VALID_GOAL_KINDS else "monthly"
    status = req.status if req.status in VALID_GOAL_STATUSES else "active"
    title = (req.title or "").strip()
    if not title:
        raise DomainValidationError("目标或项目名称不能为空")
    now_s = now_str()
    pct = max(0, min(100, int(req.progress_pct)))
    cur = conn.execute(
        """
        INSERT INTO goals_projects (
            kind, title, description, worst_case_warning, parent_id, status,
            target_date, progress_pct, meta_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            kind,
            title,
            (req.description or "").strip(),
            (req.worst_case_warning or "").strip(),
            req.parent_id,
            status,
            (req.target_date or "").strip(),
            pct,
            json.dumps(req.meta or {}, ensure_ascii=False),
            now_s,
            now_s,
        ),
    )
    conn.commit()
    return get_goal_by_id(conn, int(cur.lastrowid))


def update_goal(conn: sqlite3.Connection, goal_id: int, req: GoalReq) -> Dict[str, Any]:
    existing = conn.execute("SELECT * FROM goals_projects WHERE id = ?", (goal_id,)).fetchone()
    if existing is None:
        raise DomainNotFoundError("目标或项目不存在")
    kind = req.kind if req.kind in VALID_GOAL_KINDS else existing["kind"]
    status = req.status if req.status in VALID_GOAL_STATUSES else existing["status"]
    title = (req.title or "").strip() or existing["title"]
    pct = max(0, min(100, int(req.progress_pct)))
    conn.execute(
        """
        UPDATE goals_projects
        SET kind = ?, title = ?, description = ?, worst_case_warning = ?,
            parent_id = ?, status = ?, target_date = ?, progress_pct = ?,
            meta_json = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            kind,
            title,
            (req.description or "").strip(),
            (req.worst_case_warning or "").strip(),
            req.parent_id,
            status,
            (req.target_date or "").strip(),
            pct,
            json.dumps(req.meta or {}, ensure_ascii=False),
            now_str(),
            goal_id,
        ),
    )
    conn.commit()
    return get_goal_by_id(conn, goal_id)


def delete_goal(conn: sqlite3.Connection, goal_id: int) -> None:
    conn.execute("DELETE FROM project_logs WHERE project_id = ?", (goal_id,))
    conn.execute("UPDATE study_tasks SET project_id = NULL WHERE project_id = ?", (goal_id,))
    conn.execute("DELETE FROM goals_projects WHERE id = ?", (goal_id,))
    conn.commit()


def run_one_day_wizard(conn: sqlite3.Connection, req: OneDayWizardReq) -> Dict[str, Any]:
    lt_title = (req.long_term_goal or "").strip()
    if not lt_title:
        raise DomainValidationError("请填写一句话长期目标")
    now_s = now_str()
    today_s = now_dt().strftime("%Y-%m-%d")
    lt = create_goal(
        conn,
        GoalReq(
            kind="long_term",
            title=lt_title,
            worst_case_warning=(req.worst_case_warning or "").strip(),
            status="active",
        ),
    )
    created: Dict[str, Any] = {"long_term": lt}
    parent_id = lt["id"]
    if (req.yearly_project or "").strip():
        yp = create_goal(
            conn,
            GoalReq(kind="yearly", title=req.yearly_project.strip(), parent_id=parent_id, status="active"),
        )
        created["yearly"] = yp
        parent_id = yp["id"]
    if (req.monthly_project or "").strip():
        mp = create_goal(
            conn,
            GoalReq(kind="monthly", title=req.monthly_project.strip(), parent_id=parent_id, status="active"),
        )
        created["monthly"] = mp
        parent_id = mp["id"]
    if (req.experiment_30m or "").strip():
        exp = create_goal(
            conn,
            GoalReq(kind="experiment_30m", title=req.experiment_30m.strip(), parent_id=parent_id, status="active"),
        )
        created["experiment_30m"] = exp

    step = (req.first_step_8m or "").strip() or f"打开并写下「{(req.monthly_project or req.experiment_30m or lt_title)[:20]}」的 3 条输出大纲"
    task_title = (req.experiment_30m or req.monthly_project or lt_title).strip()
    cur = conn.execute(
        """
        INSERT INTO study_tasks (
            title, subject, planned_minutes, scheduled_time, deadline, strictness, status,
            project_id, priority_tier, task_kind, first_step_8m, is_recovery, scheduled_date, created_at
        ) VALUES (?, ?, ?, '', '', 'normal', 'pending', ?, 'core', 'build', ?, 0, ?, ?)
        """,
        (task_title, "目标推进", 60, parent_id, step, today_s, now_s),
    )
    conn.commit()
    trow = conn.execute("SELECT * FROM study_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
    created["initial_task"] = dict(trow) if trow else None
    return created


def add_project_log(conn: sqlite3.Connection, project_id: int, req: ProjectLogReq) -> Dict[str, Any]:
    proj = conn.execute("SELECT id, title FROM goals_projects WHERE id = ?", (project_id,)).fetchone()
    if proj is None:
        raise DomainNotFoundError("关联项目不存在")
    ptype = req.progress_type if req.progress_type in VALID_PROGRESS_TYPES else "internal_build"
    title = (req.title or "").strip()
    if not title:
        raise DomainValidationError("进展标题不能为空")
    log_date = (req.log_date or "").strip() or now_dt().strftime("%Y-%m-%d")
    feedback_due = ""
    if ptype == "public_release":
        try:
            d_obj = datetime.datetime.strptime(log_date[:10], "%Y-%m-%d").date()
            feedback_due = (d_obj + datetime.timedelta(days=3)).strftime("%Y-%m-%d")
        except ValueError:
            feedback_due = (now_dt().date() + datetime.timedelta(days=3)).strftime("%Y-%m-%d")
    now_s = now_str()
    cur = conn.execute(
        """
        INSERT INTO project_logs (
            project_id, log_date, progress_type, title, detail, release_url,
            feedback_due_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            project_id,
            log_date[:10],
            ptype,
            title,
            (req.detail or "").strip(),
            (req.release_url or "").strip(),
            feedback_due,
            now_s,
        ),
    )
    conn.execute("UPDATE goals_projects SET updated_at = ? WHERE id = ?", (now_s, project_id))
    conn.commit()
    row = conn.execute("SELECT * FROM project_logs WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def list_project_logs(conn: sqlite3.Connection, project_id: int, limit: int = 40) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM project_logs WHERE project_id = ? ORDER BY log_date DESC, id DESC LIMIT ?",
        (project_id, max(1, min(int(limit), 200))),
    ).fetchall()
    return [dict(r) for r in rows]


def record_log_feedback(conn: sqlite3.Connection, log_id: int, external_feedback: str) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM project_logs WHERE id = ?", (log_id,)).fetchone()
    if row is None:
        raise DomainNotFoundError("进展记录不存在")
    fb = (external_feedback or "").strip()
    if not fb:
        raise DomainValidationError("外部反馈内容不能为空")
    conn.execute(
        "UPDATE project_logs SET external_feedback = ?, feedback_recorded_at = ? WHERE id = ?",
        (fb, now_str(), log_id),
    )
    conn.commit()
    updated = conn.execute("SELECT * FROM project_logs WHERE id = ?", (log_id,)).fetchone()
    return dict(updated)


def get_output_balance_status(
    conn: sqlite3.Connection,
    today_str: Optional[str] = None,
    gap_days: int = 5,
) -> Dict[str, Any]:
    today = today_str or now_dt().strftime("%Y-%m-%d")
    last_pub = conn.execute(
        "SELECT log_date, title FROM project_logs WHERE progress_type = 'public_release' ORDER BY log_date DESC, id DESC LIMIT 1"
    ).fetchone()
    days_since_pub: Optional[int] = None
    if last_pub is not None:
        try:
            d0 = datetime.datetime.strptime(str(last_pub["log_date"])[:10], "%Y-%m-%d").date()
            d1 = datetime.datetime.strptime(today[:10], "%Y-%m-%d").date()
            days_since_pub = max(0, (d1 - d0).days)
        except ValueError:
            days_since_pub = None

    day_rows = conn.execute(
        """
        SELECT log_date,
               SUM(CASE WHEN progress_type IN ('study_prep', 'internal_build') THEN 1 ELSE 0 END) AS internal_cnt,
               SUM(CASE WHEN progress_type = 'public_release' THEN 1 ELSE 0 END) AS public_cnt
        FROM project_logs
        WHERE log_date <= ?
        GROUP BY log_date
        ORDER BY log_date DESC
        LIMIT 30
        """,
        (today,),
    ).fetchall()
    internal_streak = 0
    for r in day_rows:
        if int(r["public_cnt"] or 0) > 0:
            break
        if int(r["internal_cnt"] or 0) > 0:
            internal_streak += 1

    totals = conn.execute(
        """
        SELECT
            SUM(CASE WHEN progress_type = 'study_prep' THEN 1 ELSE 0 END) AS study_prep,
            SUM(CASE WHEN progress_type = 'internal_build' THEN 1 ELSE 0 END) AS internal_build,
            SUM(CASE WHEN progress_type = 'public_release' THEN 1 ELSE 0 END) AS public_release
        FROM project_logs
        """
    ).fetchone()
    due_rows = conn.execute(
        """
        SELECT pl.*, gp.title AS project_title
        FROM project_logs pl
        LEFT JOIN goals_projects gp ON gp.id = pl.project_id
        WHERE pl.progress_type = 'public_release'
          AND pl.feedback_due_at != ''
          AND pl.feedback_due_at <= ?
          AND (pl.external_feedback IS NULL OR pl.external_feedback = '')
        ORDER BY pl.feedback_due_at ASC
        LIMIT 10
        """,
        (today,),
    ).fetchall()
    recent_releases = conn.execute(
        """
        SELECT pl.*, gp.title AS project_title
        FROM project_logs pl
        LEFT JOIN goals_projects gp ON gp.id = pl.project_id
        WHERE pl.progress_type = 'public_release'
        ORDER BY pl.log_date DESC, pl.id DESC
        LIMIT 15
        """
    ).fetchall()

    needs_nudge = internal_streak >= max(1, int(gap_days))
    nudge_msg = ""
    if needs_nudge:
        nudge_msg = f"已连续 {internal_streak} 天仅在内部推进或学习准备，尚无公开发布；建议今天用 1 小时整理已有半成品并公开发布。"

    return {
        "today": today,
        "gap_days_threshold": int(gap_days),
        "days_since_last_public_release": days_since_pub,
        "last_public_release": dict(last_pub) if last_pub else None,
        "internal_only_streak_days": internal_streak,
        "needs_public_release_nudge": needs_nudge,
        "nudge_message": nudge_msg,
        "counts": {
            "study_prep": int(totals["study_prep"] or 0) if totals else 0,
            "internal_build": int(totals["internal_build"] or 0) if totals else 0,
            "public_release": int(totals["public_release"] or 0) if totals else 0,
        },
        "pending_feedback_releases": [dict(r) for r in due_rows],
        "recent_releases": [dict(r) for r in recent_releases],
    }
