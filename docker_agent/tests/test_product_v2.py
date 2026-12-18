from __future__ import annotations

import datetime
import time

from fastapi.testclient import TestClient

from evoke.db import db
from evoke.mcp_server import mcp
from evoke.utils import now_dt


def test_goals_wizard_output_balance_and_feedback(client: TestClient) -> None:
    # 1. Run One-Day Goal Wizard
    r_wiz = client.post(
        "/api/goals/wizard",
        json={
            "long_term_goal": "一年内发布个人效率产品",
            "worst_case_warning": "只看教程不发布半成品",
            "yearly_project": "Person Evoke v2",
            "monthly_project": "上线复盘与手环系统",
            "experiment_30m": "写一版演示文档",
            "first_step_8m": "新建文档写 3 条大纲",
        },
    )
    assert r_wiz.status_code == 200, r_wiz.text
    wiz = r_wiz.json()
    assert wiz["long_term"]["kind"] == "long_term"
    assert wiz["monthly"]["kind"] == "monthly"
    assert wiz["initial_task"]["first_step_8m"] == "新建文档写 3 条大纲"

    proj_id = wiz["monthly"]["id"]
    today = now_dt().date()

    # 2. Log 5 consecutive days of internal_build/study_prep without public_release
    for i in range(5):
        d = (today - datetime.timedelta(days=i)).strftime("%Y-%m-%d")
        ptype = "study_prep" if i % 2 == 0 else "internal_build"
        r_log = client.post(
            f"/api/goals/{proj_id}/logs",
            json={"progress_type": ptype, "title": f"内部推进 day {i}", "log_date": d},
        )
        assert r_log.status_code == 200, r_log.text

    r_bal = client.get("/api/goals/output-balance")
    assert r_bal.status_code == 200
    bal = r_bal.json()
    assert bal["internal_only_streak_days"] >= 5
    assert bal["needs_public_release_nudge"] is True

    # 3. Log a public_release 4 days ago -> should appear in pending_feedback_releases (due after 3 days)
    pub_day = (today - datetime.timedelta(days=4)).strftime("%Y-%m-%d")
    r_pub = client.post(
        f"/api/goals/{proj_id}/logs",
        json={
            "progress_type": "public_release",
            "title": "公开发布 Demo v1",
            "release_url": "https://example.com/demo",
            "log_date": pub_day,
        },
    )
    assert r_pub.status_code == 200, r_pub.text
    pub_id = r_pub.json()["log"]["id"]

    r_bal2 = client.get("/api/goals/output-balance")
    assert r_bal2.status_code == 200
    bal2 = r_bal2.json()
    assert any(x["id"] == pub_id for x in bal2["pending_feedback_releases"])

    # 4. Record external feedback
    r_fb = client.put(
        f"/api/goals/logs/{pub_id}/feedback",
        json={"external_feedback": "收到 12 条真实用户建议"},
    )
    assert r_fb.status_code == 200
    assert r_fb.json()["log"]["external_feedback"] == "收到 12 条真实用户建议"


def test_workbench_energy_states_and_distraction_loop(client: TestClient) -> None:
    today = now_dt().strftime("%Y-%m-%d")
    now_ts = int(time.time())

    # Seed poor sleep (< 5 hours = 260m) -> energy low & recovery mode recommended
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO sleep_sessions (
                bed_ts, bed_at, wakeup_ts, wakeup_at, total_minutes,
                deep_minutes, light_minutes, rem_minutes, awake_minutes, sleep_quality, updated_at
            ) VALUES (?, ?, ?, ?, 260, 40, 180, 40, 10, 52, ?)
            """,
            (now_ts - 20000, f"{today} 02:30:00", now_ts - 1800, f"{today} 06:50:00", f"{today} 06:55:00"),
        )

    r_wb = client.get(f"/api/workbench?date={today}")
    assert r_wb.status_code == 200, r_wb.text
    wb = r_wb.json()
    assert wb["energy"]["energy_level"] == "low"
    other_day = now_dt().date() + datetime.timedelta(days=1)
    assert client.get(f"/api/workbench?date={other_day}").json()["energy"]["sleep_minutes"] is None
    assert wb["workbench_state"] == "recovery"

    # Accept recovery plan
    r_rec = client.post("/api/workbench/recovery-accept", json={"postpone_heavy": True})
    assert r_rec.status_code == 200

    # Switch back to normal mode -> ready state
    r_mode = client.post("/api/workbench/mode", json={"mode": "normal", "date": today})
    assert r_mode.status_code == 200
    assert r_mode.json()["workbench_state"] == "ready"

    # Start 8-minute micro-start -> focusing state
    r_micro = client.post("/api/workbench/micro-start", json={"first_step": "写下标题", "minutes": 8, "enable_dnd": False})
    assert r_micro.status_code == 200, r_micro.text
    assert r_micro.json()["session"]["session_kind"] == "micro_8m"

    r_wb2 = client.get(f"/api/workbench?date={today}")
    assert r_wb2.json()["workbench_state"] == "focusing"

    # Stop micro session
    r_stop = client.post("/api/study/focus/stop", json={"status": "completed", "mark_task_completed": False})
    assert r_stop.status_code == 200

    # Distraction 3-choice handling: research -> temp whitelist, tired -> 15m rest, stuck -> ok
    r_res = client.post("/api/workbench/distraction-choice", json={"choice": "research", "app_or_domain": "bilibili.com"})
    assert r_res.status_code == 200
    assert any(x["pattern"] == "bilibili.com" for x in r_res.json()["temp_whitelist"])

    r_tired = client.post("/api/workbench/distraction-choice", json={"choice": "tired"})
    assert r_tired.status_code == 200
    assert r_tired.json()["rest_until"] is not None

    r_stuck = client.post("/api/workbench/distraction-choice", json={"choice": "stuck", "note": "不知道接口怎么写"})
    assert r_stuck.status_code == 200


def test_on_demand_review_bundle_save_apply_and_notes(client: TestClient) -> None:
    # A complete day keeps fixed 09:00–11:10 samples in the past in every time zone.
    review_day = str(now_dt().date() - datetime.timedelta(days=1))

    # Seed screen telemetry: study_input (Obsidian) + build_output (Cursor) + distraction (Bilibili)
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO telemetry_events (
                event_id, device_id, source, event_type, app_name, detail, category, started_at, ended_at, duration_sec
            ) VALUES
                ('ev_study_1', 'mac-local', 'mac_bridge', 'app_usage', 'Obsidian', 'notes', 'focus', ?, ?, 1200),
                ('ev_build_1', 'mac-local', 'mac_bridge', 'app_usage', 'Cursor', 'code', 'focus', ?, ?, 2400),
                ('ev_dist_1', 'mac-local', 'mac_bridge', 'app_usage', 'Bilibili', 'video', 'distraction', ?, ?, 600)
            """,
            (
                f"{review_day} 09:00:00", f"{review_day} 09:20:00",
                f"{review_day} 10:00:00", f"{review_day} 10:40:00",
                f"{review_day} 11:00:00", f"{review_day} 11:10:00",
            ),
        )

    # Fetch full review bundle
    r_bundle = client.get(f"/api/review/bundle?date={review_day}&days=7")
    assert r_bundle.status_code == 200, r_bundle.text
    b = r_bundle.json()
    assert b["screen_and_learning"]["study_minutes"] == 20.0
    assert b["screen_and_learning"]["build_minutes"] == 40.0
    assert b["screen_and_learning"]["distraction_minutes"] == 10.0
    assert len(b["sleep_focus_series"]) == 7

    # Save AI daily review
    r_save = client.put(
        f"/api/reviews/{review_day}",
        json={
            "summary_md": "今日创作产出 40m，学习输入 20m，节奏良好。",
            "health_analysis": "睡眠与心率正常。",
            "learning_analysis": "专注率较高，干扰极少。",
            "output_analysis": "建议明日整理已有成果做一次公开发布。",
            "suggestions": ["先做 8 分钟写出发布提纲"],
            "next_first_step": "打开 README 写 3 条核心亮点",
            "source": "ai_mcp",
        },
    )
    assert r_save.status_code == 200, r_save.text
    assert r_save.json()["review"]["source"] == "ai_mcp"

    # Apply review plan (creates task + note + locks next first step)
    r_apply = client.post(
        "/api/review/apply-plan",
        json={
            "date": review_day,
            "tasks": [
                {
                    "title": "发布 Demo 帖",
                    "priority_tier": "core",
                    "task_kind": "build",
                    "planned_minutes": 60,
                    "first_step_8m": "写出标题和 3 张截图说明",
                }
            ],
            "next_first_step": "写出标题和 3 张截图说明",
            "notes": [{"title": "外部 AI 灵感", "content": "把健康和产出做对照非常有价值", "tags": ["产品"], "source": "external_ai"}],
        },
    )
    assert r_apply.status_code == 200, r_apply.text
    assert len(r_apply.json()["created_tasks"]) == 1
    assert len(r_apply.json()["created_notes"]) == 1

    # Convert note to project
    note_id = r_apply.json()["created_notes"][0]["id"]
    r_conv = client.post(f"/api/notes/{note_id}/convert-project", json={"kind": "monthly"})
    assert r_conv.status_code == 200
    assert r_conv.json()["project"]["title"] == "外部 AI 灵感"

    # Intervention stats endpoint
    r_ist = client.get("/api/interventions/stats")
    assert r_ist.status_code == 200


def test_mcp_tools_registered() -> None:
    tool_names = set(mcp._tool_manager._tools.keys()) if hasattr(mcp, "_tool_manager") else set()
    if tool_names:
        for expected in (
            "context_get_now",
            "band_get_snapshot",
            "evoke_get_workbench",
            "evoke_get_review_bundle",
            "evoke_save_daily_review",
            "evoke_apply_review_plan",
            "evoke_upsert_goal",
            "evoke_log_project_progress",
            "evoke_save_note",
        ):
            assert expected in tool_names, f"Missing MCP tool: {expected}"


def test_workbench_uses_effective_task_day(client: TestClient) -> None:
    today = now_dt().date()
    tomorrow = today + datetime.timedelta(days=1)
    for title, timing in [
        ("today", {"scheduled_time": f"{today} 14:00"}),
        ("future", {"scheduled_time": f"{tomorrow} 09:15"}),
        ("deadline only", {"deadline": f"{tomorrow} 10:00"}),
        ("postponed", {"scheduled_date": str(tomorrow), "scheduled_time": f"{today} 12:00"}),
        ("backlog", {}),
    ]:
        assert client.post("/api/study/tasks", json={"title": title, **timing}).is_success
    wb = client.get("/api/workbench").json()
    assert [t["title"] for t in wb["top_tasks"]] == ["today", "backlog"]
    assert wb["all_pending_count"] == 2
    assert {t["title"] for t in client.get(f"/api/workbench?date={tomorrow}").json()["top_tasks"]} == {
        "future", "deadline only", "postponed"
    }


async def test_conversation_reschedules_without_duplicate(client: TestClient, monkeypatch) -> None:
    from evoke import mcp_server

    async def local_request(method, path, payload=None):
        response = client.request(method, path, json=payload)
        response.raise_for_status()
        return response.json()

    monkeypatch.setattr(mcp_server, "_web_request", local_request)
    await mcp_server.evoke_upsert_schedule(
        title="英语复述", time="09:00", mode="workday", message="先精听",
        sync_calendar=False, sync_alarm=False, push_notify=False,
    )
    original = (await mcp_server.evoke_get_schedule())["items"][0]
    await mcp_server.evoke_update_schedule("recurring", original["id"], {"time": "09:30"})
    items = (await mcp_server.evoke_get_schedule())["items"]
    assert len(items) == 1
    assert items[0]["time"] == "09:30"
    for field in ("id", "message", "mode", "sync_alarm", "sync_calendar", "push_notify"):
        assert items[0][field] == original[field]
