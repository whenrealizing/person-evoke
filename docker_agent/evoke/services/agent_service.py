from __future__ import annotations

import asyncio
import contextlib
import json
import re
import sqlite3
from typing import Any, Dict, List, Optional

import httpx

from evoke.config import RPK_APP_ID, get_settings
from evoke.services.activity_storage import day_bounds
from evoke.db import db
from evoke.schemas.agent import SceneApplyReq
from evoke.schemas.study import FocusStartReq, FocusStopReq
from evoke.services.band_manager import alert_band, band_manager, trigger_mac_find_phone
from evoke.services.exceptions import DomainValidationError
from evoke.services.health_service import get_health_overview
from evoke.services.review_service import compute_workbench_state, handle_distraction_choice
from evoke.services.study_service import (
    complete_active_checkin,
    extend_active_focus,
    format_focus_session,
    push_focus_music_hud,
    start_study_focus,
    stop_study_focus,
    sync_rpk_state_bg,
)
from evoke.services.weather_service import sync_weather_to_band
from evoke.state import app_state, event_bus
from evoke.utils import now_dt, now_str, parse_hhmm


def build_briefing_data(conn: sqlite3.Connection) -> Dict[str, Any]:
    now = now_dt()
    today_prefix = now.strftime("%Y-%m-%d")
    cfg = db.get_monitor_config(conn)
    snap = conn.execute("SELECT * FROM health_snapshots ORDER BY id DESC LIMIT 1").fetchone()
    active_focus = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
    pending_tasks = conn.execute(
        "SELECT * FROM study_tasks WHERE status IN ('pending', 'active', 'overdue') ORDER BY id DESC"
    ).fetchall()
    overdue_count = sum(1 for t in pending_tasks if t["status"] == "overdue")
    events = conn.execute(
        "SELECT * FROM calendar_events WHERE enabled = 1 AND end_time >= ? ORDER BY start_time ASC LIMIT 5",
        (now.strftime("%Y-%m-%d %H:%M"),),
    ).fetchall()
    act_rows = conn.execute(
        "SELECT category, SUM(duration_sec) AS secs FROM mac_activity_history WHERE created_at >= ? AND created_at < ? GROUP BY category",
        day_bounds(today_prefix),
    ).fetchall()
    cat_sec = {r["category"]: int(r["secs"] or 0) for r in act_rows}
    focus_min = round(cat_sec.get("focus", 0) / 60, 1)
    distract_min = round(cat_sec.get("distraction", 0) / 60, 1)
    neutral_min = round(cat_sec.get("neutral", 0) / 60, 1)
    tracked_min = focus_min + distract_min
    focus_ratio = round((focus_min / tracked_min) * 100) if tracked_min > 0 else None

    snap_d = dict(snap) if snap else {}
    health_ov = get_health_overview(conn, days=7, limit=40)
    h_latest = health_ov.get("latest") or {}
    cached_stats = (app_state.cached_sync_state or {}).get("stats") or {}
    cached_bat = (app_state.cached_sync_state or {}).get("battery") or {}
    bat = snap_d.get("battery_percent") if snap_d.get("battery_percent") is not None else cached_bat.get("level_percent")
    steps = snap_d.get("steps") if snap_d.get("steps") is not None else cached_stats.get("steps")
    hr = snap_d.get("heart_rate_bpm") if snap_d.get("heart_rate_bpm") is not None else (cached_stats.get("heart_rate_bpm") or h_latest.get("heart_rate_bpm"))
    spo2_val = snap_d.get("spo2_percent") if snap_d.get("spo2_percent") is not None else h_latest.get("spo2_percent")
    stress_val = snap_d.get("stress_score") if snap_d.get("stress_score") is not None else h_latest.get("stress_score")
    latest_sleep = health_ov.get("latest_sleep")
    next_ev = dict(events[0]) if events else None

    tips: List[str] = []
    if overdue_count > 0:
        tips.append(f"有 {overdue_count} 项学习任务已逾期，建议优先开启 25 分钟番茄清理。")
    if active_focus is None and pending_tasks:
        tips.append(f"当前待办 {len(pending_tasks)} 项，推荐开启专注监督防走神。")
    if bat is not None and not snap_d.get("charging") and bat <= int(cfg.get("battery_low_threshold", 20)):
        tips.append(f"手环电量仅剩 {bat}%，请尽快充电。")
    if tracked_min >= 10 and focus_ratio < 70:
        tips.append(f"今日电脑专注率 {focus_ratio}%（摸鱼 {distract_min} 分钟），注意减少干扰应用。")
    if next_ev:
        tips.append(f"下一日程：{next_ev['start_time'][11:16]} {next_ev['title']}")
    if not tips:
        tips.append("当前节奏良好，保持专注与规律喝水！")

    summary_line = (
        f"电量 {bat if bat is not None else '--'}% · 步数 {steps if steps is not None else '--'} · "
        f"专注率 {str(focus_ratio) + '%' if focus_ratio is not None else '暂无数据'} · 待办 {len(pending_tasks)} 项"
    )
    wb = compute_workbench_state(conn, today_prefix)
    return {
        "generated_at": now_str(),
        "battery_percent": bat,
        "charging": bool(snap_d.get("charging") if snap_d else cached_bat.get("charging")),
        "steps": steps,
        "heart_rate_bpm": hr,
        "spo2_percent": spo2_val,
        "stress_score": stress_val,
        "latest_sleep": latest_sleep,
        "focus_minutes": focus_min,
        "distraction_minutes": distract_min,
        "neutral_minutes": neutral_min,
        "focus_ratio_percent": focus_ratio,
        "active_focus": format_focus_session(active_focus),
        "pending_tasks_count": len(pending_tasks),
        "overdue_tasks_count": overdue_count,
        "next_event": next_ev,
        "current_mac_app": app_state.current_mac_app,
        "weather": app_state.cached_weather,
        "active_scene": cfg.get("active_scene", "daily"),
        "energy_score": wb["energy"]["energy_score"],
        "energy_level": wb["energy"]["energy_level"],
        "workbench_state": wb["workbench_state"],
        "core_focus_minutes": wb["core_progress"]["done_minutes"],
        "free_mode_active": wb["core_progress"]["free_mode_active"],
        "summary_line": summary_line,
        "recommendation": " ".join(tips),
    }


async def push_briefing() -> Dict[str, Any]:
    with db.connect() as conn:
        b = build_briefing_data(conn)
    res = await alert_band(
        title="Person Evoke 状态简报",
        message=f"{b['summary_line']}｜{b['recommendation']}",
        level="normal",
        source="agent",
    )
    return {"ok": True, "briefing": b, "push_result": res}


async def apply_scene(req: SceneApplyReq, push_rpk: bool = True) -> Dict[str, Any]:
    scene = (req.scene or "").strip().lower()
    if scene not in ("deep_focus", "daily", "rest"):
        raise DomainValidationError("不支持的场景类型，应为 deep_focus / daily / rest")

    with db.connect() as conn:
        active_focus = conn.execute("SELECT * FROM focus_sessions WHERE status = 'active' ORDER BY id DESC LIMIT 1").fetchone()
        if scene == "deep_focus":
            cfg = db.save_monitor_config(
                conn,
                {"active_scene": "deep_focus", "mac_monitor_enabled": True, "distraction_grace_sec": 20, "study_supervision_enabled": True},
            )
        elif scene == "daily":
            cfg = db.save_monitor_config(
                conn,
                {"active_scene": "daily", "mac_monitor_enabled": True, "distraction_grace_sec": 45},
            )
        else:
            cfg = db.save_monitor_config(conn, {"active_scene": "rest"})

    actions: List[str] = []
    dnd_enabled = scene in ("deep_focus", "rest")
    with contextlib.suppress(Exception):
        await band_manager.run(lambda band: band.set_dnd(dnd_enabled))
        actions.append(f"手环勿扰已{'开启' if dnd_enabled else '关闭'}")

    focus_res = None
    if scene == "deep_focus" and active_focus is None:
        focus_res = await start_study_focus(
            FocusStartReq(title="深度冲刺", planned_minutes=45, checkin_interval_min=20, grace_minutes=3, strictness="strict"),
            push_rpk=False,
        )
        actions.append("已启动 45 分钟严格专注")
    elif scene == "daily" and active_focus is not None and active_focus["title"] == "深度冲刺":
        await stop_study_focus(FocusStopReq(status="aborted", mark_task_completed=False), push_rpk=False)
        actions.append("已中止深度冲刺计时")
    elif scene == "rest" and active_focus is not None:
        await stop_study_focus(FocusStopReq(status="completed", mark_task_completed=False), push_rpk=False)
        actions.append("已结束当前专注")

    note_map = {
        "deep_focus": ("深度冲刺已启动", "已开启勿扰并激活防摸鱼（宽限 20 秒），专注冲刺！"),
        "daily": ("已切回日常办公", "手环勿扰已关闭，日常监控继续运行。"),
        "rest": ("进入午休勿扰模式", "手环已静音勿扰，好好放松休息。"),
    }
    title, msg = note_map[scene]
    with contextlib.suppress(Exception):
        await alert_band(title, msg, level="gentle", source="agent")

    db.log_action("web", f"scene:{scene}", "ok", "; ".join(actions) or scene)
    event_bus.broadcast("scene_update", {"scene": scene, "config": cfg, "dnd_enabled": dnd_enabled})
    if push_rpk:
        asyncio.create_task(sync_rpk_state_bg(alert_text=title))
    return {"ok": True, "scene": scene, "config": cfg, "actions": actions, "focus": focus_res}


async def llm_fallback(text: str, conn: sqlite3.Connection) -> Optional[str]:
    settings = get_settings()
    api_key = settings.llm_api_key.strip()
    if not api_key:
        return None
    base_url = settings.llm_base_url.rstrip("/")
    model = settings.llm_model
    brief = build_briefing_data(conn)
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "你是 Person Evoke 手环智能监督助手。请结合当前状态用中文简短回复，不超过120字。",
            },
            {"role": "user", "content": f"当前状态：{json.dumps(brief, ensure_ascii=False)}\n用户指令：{text}"},
        ],
        "temperature": 0.4,
        "max_tokens": 220,
    }
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {api_key}"},
            )
            resp.raise_for_status()
            data = resp.json()
        return str(data["choices"][0]["message"]["content"]).strip()
    except Exception:
        return None


async def run_agent_command(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise DomainValidationError("请输入自然语言指令")
    low = text.lower()

    if any(k in text for k in ("打卡", "签退", "已到", "checkin")):
        fmt = await complete_active_checkin(source="agent_cmd")
        if not fmt:
            return {"ok": True, "action": "focus_checkin", "reply": "当前没有进行中的专注会话。"}
        await push_focus_music_hud()
        return {"ok": True, "action": "focus_checkin", "reply": f"已为「{fmt['title']}」完成本次打卡，继续加油！"}

    ext_m = re.search(r"延长\s*(\d+)\s*分", text)
    if ext_m or "加时" in text:
        mins = int(ext_m.group(1)) if ext_m else 5
        fmt = await extend_active_focus(mins, source="agent_cmd")
        if not fmt:
            return {"ok": True, "action": "focus_extend", "reply": "当前没有进行中的专注会话。"}
        await push_focus_music_hud()
        return {"ok": True, "action": "focus_extend", "reply": f"已将「{fmt['title']}」延长 {mins} 分钟（共 {fmt['planned_minutes']} 分钟）。"}

    if any(k in text for k in ("结束专注", "停止专注", "完成专注", "stop focus")):
        res = await stop_study_focus(FocusStopReq(status="completed", mark_task_completed=False))
        return {"ok": True, "action": "focus_stop", "reply": "已结束当前专注会话。", "result": res}

    if any(k in text for k in ("深度冲刺", "冲刺模式", "deep focus")):
        res = await apply_scene(SceneApplyReq(scene="deep_focus"))
        return {"ok": True, "action": "scene:deep_focus", "reply": "已进入「深度冲刺」模式（勿扰已开 + 45m严格专注）。", "result": res}
    if any(k in text for k in ("日常办公", "办公模式", "daily mode")):
        res = await apply_scene(SceneApplyReq(scene="daily"))
        return {"ok": True, "action": "scene:daily", "reply": "已切换至「日常办公」模式。", "result": res}
    if any(k in text for k in ("午休模式", "休息模式", "rest mode")):
        res = await apply_scene(SceneApplyReq(scene="rest"))
        return {"ok": True, "action": "scene:rest", "reply": "已进入「午休勿扰」模式。", "result": res}

    if any(k in text for k in ("关闭勿扰", "取消勿扰", "勿扰关", "dnd off")):
        await band_manager.run(lambda b: b.set_dnd(False))
        db.log_action("agent_cmd", "dnd", "ok", "enabled=False")
        return {"ok": True, "action": "dnd:off", "reply": "已关闭手环勿扰模式。"}
    if any(k in text for k in ("开启勿扰", "打开勿扰", "勿扰开", "静音手环", "dnd on")):
        await band_manager.run(lambda b: b.set_dnd(True))
        db.log_action("agent_cmd", "dnd", "ok", "enabled=True")
        return {"ok": True, "action": "dnd:on", "reply": "已开启手环勿扰模式。"}

    wm = re.search(r"(?:同步)?天气(?:\s+([^\s，。,.]+))?", text)
    if wm or "weather" in low:
        city = wm.group(1) if (wm and wm.group(1)) else None
        res = await sync_weather_to_band(city=city, source="agent_cmd")
        w = res["weather"]
        return {
            "ok": True,
            "action": "weather_sync",
            "reply": f"已将 {w['city']} 实时天气（{w['current']['temp_c']}°C {w['current']['condition_text']}）同步到手环表盘。",
            "result": res,
        }

    tm = re.search(r"(\d{1,2}[:：]\d{1,2})", text)
    if tm and "闹钟" in text:
        hhmm_raw = tm.group(1).replace("：", ":")
        h, m, hhmm = parse_hhmm(hhmm_raw)
        mode = "everyday"
        if "工作日" in text:
            mode = "workday"
        elif "周末" in text:
            mode = "custom"
        elif any(k in text for k in ("一次", "明天", "明早", "今天")):
            mode = "once"
        clean_label = re.sub(r"\d{1,2}[:：]\d{1,2}", "", text)
        for sw in ("加个闹钟", "新建闹钟", "设个闹钟", "定个闹钟", "闹钟", "工作日", "每天", "明天", "明早", "今天", "一次", "一个"):
            clean_label = clean_label.replace(sw, " ")
        label = clean_label.strip() or "Agent 闹钟"
        res = await band_manager.run(lambda b: b.add_alarm(hour=h, minute=m, label=label, mode=mode, week_days=0x60 if "周末" in text else 0))
        db.log_action("agent_cmd", "add_alarm", "ok", f"{hhmm} {label} {mode}")
        return {"ok": True, "action": "add_alarm", "reply": f"已添加手环闹钟 {hhmm}「{label}」({mode})。", "result": res}

    if any(k in text for k in ("专注", "番茄", "学习", "focus")):
        dur_m = re.search(r"(\d+)\s*(?:分钟|分|min|m)", text, re.I)
        if not dur_m:
            hr_m = re.search(r"(\d+)\s*(?:小时|h)", text, re.I)
            planned = int(hr_m.group(1)) * 60 if hr_m else 25
        else:
            planned = int(dur_m.group(1))
        strictness = "strict" if "严格" in text else ("gentle" if "温和" in text else "normal")
        title_clean = re.sub(r"\d+\s*(?:分钟|分|小时|min|m|h)", "", text, flags=re.I)
        for sw in ("开启", "开始", "接下来", "开勿扰", "并开勿扰", "勿扰", "专注", "学习", "番茄", "严格", "温和", "标准", "模式"):
            title_clean = title_clean.replace(sw, " ")
        title = title_clean.strip(" ，。,.：:") or "深度专注学习"
        if "勿扰" in text:
            with contextlib.suppress(Exception):
                await band_manager.run(lambda b: b.set_dnd(True))
        res = await start_study_focus(
            FocusStartReq(title=title, planned_minutes=planned, checkin_interval_min=min(20, max(5, planned // 2)), strictness=strictness)
        )
        return {"ok": True, "action": "focus_start", "reply": f"已开始「{title}」{planned} 分钟（{strictness}），已通知手环。", "result": res}

    if any(k in text for k in ("简报", "状态总结", "总结今天", "briefing")):
        if any(k in text for k in ("推", "发", "手环")):
            b = await push_briefing()
            return {"ok": True, "action": "briefing_push", "reply": f"已将简报推送到手环：{b['briefing']['summary_line']}", "result": b}
        with db.connect() as conn:
            b = build_briefing_data(conn)
        return {"ok": True, "action": "briefing", "reply": f"{b['summary_line']}｜建议：{b['recommendation']}", "result": b}

    nm = re.match(r"^(?:提醒我?|推送|发给手环|通知)[:：\s]*(.+)$", text)
    if nm:
        content = nm.group(1).strip()
        res = await alert_band("Agent 指令提醒", content, level="normal", source="agent_cmd")
        return {"ok": True, "action": "notify", "reply": f"已推送至手环：{content}", "result": res}

    with db.connect() as conn:
        llm_reply = await llm_fallback(text, conn)
    if llm_reply:
        db.log_action("agent_cmd", "llm_chat", "ok", text[:80])
        return {"ok": True, "action": "llm", "reply": llm_reply}

    return {
        "ok": True,
        "action": "help",
        "reply": "常用指令：「专注45分钟 写论文」「07:30 闹钟 起床 工作日」「同步天气 上海」「开启勿扰」「深度冲刺」「推送简报」「提醒 喝水」",
    }


async def on_band_event(evt: Dict[str, Any]) -> None:
    record = {"at": now_str(), **evt}
    app_state.recent_band_events.appendleft(record)
    event_bus.broadcast("band_event", record)
    etype = evt.get("type")

    if etype == "media_key":
        key = evt.get("key")
        if key in ("play", "pause"):
            res = await complete_active_checkin(source="band_button")
            if res is not None:
                asyncio.create_task(push_focus_music_hud(1, f"已打卡 ✓ {res['title']}", f"剩 {max(0, (res['remaining_seconds']+59)//60)}m"))
            else:
                db.log_action("band_button", "media_sync", "ok", "play/pause -> sync hud & rpk")
                asyncio.create_task(push_focus_music_hud())
                asyncio.create_task(sync_rpk_state_bg(alert_text="已刷新同步", launch=False))
        elif key == "next":
            res = await extend_active_focus(5, source="band_button")
            if res is not None:
                asyncio.create_task(push_focus_music_hud(1, f"已延长 +5m · {res['title']}", f"共 {res['planned_minutes']}m"))
            else:
                with contextlib.suppress(Exception):
                    await apply_scene(SceneApplyReq(scene="deep_focus"), push_rpk=True)
                db.log_action("band_button", "scene:deep_focus", "ok", "next key -> start deep_focus")
                asyncio.create_task(push_focus_music_hud())
        elif key == "prev":
            with db.connect() as conn:
                has_active = conn.execute("SELECT id FROM focus_sessions WHERE status = 'active' LIMIT 1").fetchone() is not None
            if has_active:
                with contextlib.suppress(Exception):
                    await stop_study_focus(FocusStopReq(status="aborted", mark_task_completed=False), push_rpk=True)
                db.log_action("band_button", "focus_stop", "ok", "prev key -> stop focus")
                asyncio.create_task(push_focus_music_hud())
            else:
                snap = (app_state.cached_sync_state or {}).get("battery") or {}
                stats = (app_state.cached_sync_state or {}).get("stats") or {}
                bat = snap.get("level_percent", "--")
                steps = stats.get("steps", "--")
                asyncio.create_task(
                    alert_band("手环状态速览", f"电量 {bat}% · 今日步数 {steps}", level="gentle", source="band_button")
                )
                asyncio.create_task(sync_rpk_state_bg(alert_text="已同步最新状态", launch=False))
        elif key == "volume":
            vol = evt.get("volume")
            if isinstance(vol, int) and vol > 50:
                with contextlib.suppress(Exception):
                    await apply_scene(SceneApplyReq(scene="deep_focus"), push_rpk=True)
                db.log_action("band_button", "vol_up", "ok", f"vol={vol} -> deep_focus")
                asyncio.create_task(push_focus_music_hud())
            elif isinstance(vol, int) and vol < 50:
                with contextlib.suppress(Exception):
                    await apply_scene(SceneApplyReq(scene="daily"), push_rpk=True)
                db.log_action("band_button", "vol_down", "ok", f"vol={vol} -> daily")
                asyncio.create_task(push_focus_music_hud())
    elif etype == "camera_shutter":
        db.log_action("band_button", "camera_shutter", "ok", "sync rpk + push briefing")
        with db.connect() as conn:
            b = build_briefing_data(conn)
        asyncio.create_task(push_focus_music_hud())
        asyncio.create_task(sync_rpk_state_bg(alert_text="快门触发：已刷新同步", launch=True))
        asyncio.create_task(alert_band("状态已同步", b["summary_line"], level="gentle", source="band_button"))
    elif etype == "music_get":
        asyncio.create_task(push_focus_music_hud())
    elif etype in ("notif_open_on_phone", "notif_dismiss"):
        with db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM focus_sessions WHERE status = 'active' AND checkin_pending_since != '' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is not None:
            res = await complete_active_checkin(source="band_notif")
            if res is not None:
                asyncio.create_task(push_focus_music_hud(1, f"通知打卡 ✓ {res['title']}", "继续专注"))
    elif etype == "find_phone" and evt.get("active"):
        db.log_action("band_button", "find_phone", "ok", "triggered from band -> mac alert")
        event_bus.broadcast("band_find_phone", {"at": now_str()})
        asyncio.create_task(trigger_mac_find_phone())
    elif etype == "weather_request":
        with db.connect() as conn:
            auto = bool(db.get_monitor_config(conn).get("weather_auto_sync", True))
        now = now_dt()
        if auto and (app_state.last_weather_sync_at is None or (now - app_state.last_weather_sync_at).total_seconds() >= 900):
            asyncio.create_task(sync_weather_to_band(source="band_weather_req"))
    elif etype == "rpk_installed":
        db.log_action("band_rpk", "installed", "ok", "band reported rpk install finished")
        event_bus.broadcast("rpk_installed", {"at": now_str()})
    elif etype == "rpk_status_request":
        hs_app = str(evt.get("app_id") or RPK_APP_ID)
        db.log_action("band_rpk", "status_req", "ok", hs_app)
        asyncio.create_task(sync_rpk_state_bg(app_id=hs_app, launch=False))
    elif etype == "rpk_status_report":
        db.log_action("band_rpk", f"status_report:{evt.get('status')}", "ok", str(evt.get("app_id") or ""))
    elif etype == "rpk_handshake":
        pid = evt.get("pid")
        hs_app = str(evt.get("app_id") or RPK_APP_ID)
        db.log_action("band_rpk", f"handshake:{pid}", "ok", hs_app)
        if pid in (4, 5, 6):
            asyncio.create_task(sync_rpk_state_bg(app_id=hs_app, launch=False))
    elif etype == "rpk_message":
        app_id = str(evt.get("app_id") or RPK_APP_ID)
        data = evt.get("data")
        if isinstance(data, str) and data.lstrip().startswith(("{", "[")):
            with contextlib.suppress(Exception):
                data = json.loads(data)
        if data is None and isinstance(evt.get("text"), str):
            with contextlib.suppress(Exception):
                data = json.loads(evt["text"])
        if isinstance(data, dict):
            act = str(data.get("action") or "").lower()
            db.log_action("band_rpk", f"msg:{act or 'raw'}", "ok", str(evt.get("text") or "")[:120])
            if act == "checkin":
                res = await complete_active_checkin(source="band_rpk")
                msg = f"打卡成功 ✓ {res['title']}" if res else "暂无专注中任务"
                asyncio.create_task(sync_rpk_state_bg(alert_text=msg, app_id=app_id, launch=False))
            elif act == "extend":
                mins = max(1, min(60, int(data.get("minutes", 5))))
                res = await extend_active_focus(mins, source="band_rpk")
                msg = f"已延长 +{mins}m" if res else "暂无专注中任务"
                asyncio.create_task(sync_rpk_state_bg(alert_text=msg, app_id=app_id, launch=False))
            elif act == "scene":
                sc = str(data.get("scene") or "daily")
                with contextlib.suppress(Exception):
                    await apply_scene(SceneApplyReq(scene=sc), push_rpk=False)
                sc_name = {"deep_focus": "深度冲刺", "daily": "日常办公", "rest": "午休勿扰"}.get(sc, sc)
                asyncio.create_task(sync_rpk_state_bg(alert_text=f"已切至 {sc_name}", app_id=app_id, launch=False))
            elif act == "stop":
                with contextlib.suppress(Exception):
                    await stop_study_focus(FocusStopReq(status="aborted", mark_task_completed=False), push_rpk=False)
                asyncio.create_task(sync_rpk_state_bg(alert_text="专注已结束", app_id=app_id, launch=False))
            elif act == "complete":
                with contextlib.suppress(Exception):
                    await stop_study_focus(FocusStopReq(status="completed", mark_task_completed=True), push_rpk=False)
                asyncio.create_task(sync_rpk_state_bg(alert_text="已完成 ✓", app_id=app_id, launch=False))
            elif act == "micro_start":
                with db.connect() as conn:
                    wb = compute_workbench_state(conn)
                top_task = wb["top_tasks"][0] if wb["top_tasks"] else None
                title = (top_task["title"] if top_task else wb["suggested_micro_step"]) or "8分钟起步"
                with contextlib.suppress(Exception):
                    await band_manager.run(lambda b: b.set_dnd(True))
                await start_study_focus(
                    FocusStartReq(
                        task_id=top_task["id"] if top_task else None,
                        title=f"8m起步·{title[:12]}",
                        planned_minutes=8,
                        checkin_interval_min=0,
                        grace_minutes=3,
                        strictness="gentle",
                        session_kind="micro_8m",
                        project_id=top_task.get("project_id") if top_task else None,
                        deliverable=wb["suggested_micro_step"],
                    ),
                    push_rpk=False,
                )
                asyncio.create_task(sync_rpk_state_bg(alert_text="8分钟起步已开始", app_id=app_id, launch=False))
            elif act == "continue_hour":
                with db.connect() as conn:
                    wb = compute_workbench_state(conn)
                top_task = wb["top_tasks"][0] if wb["top_tasks"] else None
                title = (top_task["title"] if top_task else "核心专注")
                await start_study_focus(
                    FocusStartReq(
                        task_id=top_task["id"] if top_task else None,
                        title=title,
                        planned_minutes=52,
                        checkin_interval_min=25,
                        grace_minutes=3,
                        strictness="normal",
                        session_kind="focus",
                        project_id=top_task.get("project_id") if top_task else None,
                    ),
                    push_rpk=False,
                )
                asyncio.create_task(sync_rpk_state_bg(alert_text="继续完成核心 1 小时", app_id=app_id, launch=False))
            elif act == "distract_choice":
                choice = str(data.get("choice") or "research")
                with contextlib.suppress(Exception):
                    await handle_distraction_choice(choice)
            elif act == "sync":
                asyncio.create_task(sync_rpk_state_bg(alert_text="已刷新 ✓", app_id=app_id, launch=False))
        else:
            db.log_action("band_rpk", "msg:raw", "ok", str(evt.get("text") or "")[:120])
