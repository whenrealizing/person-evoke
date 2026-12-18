import { activityTime, renderDay, renderScreenActivity, taskDay } from "./day.js";
import { matchesDayOffset, renderAgenda } from "./schedule.js";
import { todayDateStr } from "../api.js";
import { api, escapeHtml, fmtCountdown, fmtMinutesCountdown, showToast, withBtn } from "../api.js";
import { MODE_TEXT, STRICT_TEXT, state } from "../store.js";

export function updateLiveDot() {
  const dot = document.getElementById("sb-live-dot");
  const txt = document.getElementById("sb-live-text");
  if (!dot || !txt) return;
  if (state.bridgeOk && state.sseOpen) {
    dot.className = "dot ok";
    txt.textContent = "桥接与实时流在线";
  } else if (state.bridgeOk) {
    dot.className = "dot warn";
    txt.textContent = "桥接在线 · SSE重连";
  } else {
    dot.className = "dot err";
    txt.textContent = "桥接离线";
  }
}

export async function refreshHealth(btn = null) {
  await withBtn(btn, null, async () => {
    try {
      const d = await api("/api/health");
      state.bridgeOk = !!d.bridge_ok;
      updateLiveDot();
      document.getElementById("sb-band-dot").className = "dot " + (d.band_connected ? "ok" : "");
      document.getElementById("sb-band-text").textContent = d.band_connected ? "手环已连接" : "手环未连接";
      document.getElementById("sb-time").textContent = (d.local_time || "").slice(11) || "--:--:--";
      const date = document.getElementById("today-date");
      const today = new Date(d.local_time || Date.now());
      if (!Number.isNaN(today.getTime())) {
        date.textContent = today.toLocaleDateString("zh-CN", { month: "long", day: "numeric", weekday: "long" });
      }
      const sp = document.getElementById("nav-pill-study");
      sp.textContent = d.active_focus ? "专注中" : String(state.workbench?.all_pending_count ?? d.study_pending_count ?? 0);
      sp.classList.toggle("live", !!d.active_focus);
      document.getElementById("nav-pill-sched").textContent = String(
        state.scheduleSummary.enabled_count ?? ((d.calendar_count ?? 0) + (d.routine_count ?? 0) + state.alarms.size),
      );
      if (btn) showToast("连接状态已刷新", "ok");
    } catch (e) {
      if (btn) showToast("状态检查失败: " + e.message, "err");
    }
  });
}

export function applyBatteryUI(bat) {
  if (!bat) return;
  const pct = Math.max(0, Math.min(100, Number(bat.level_percent ?? 0)));
  const has = bat.level_percent != null;
  const mBat = document.getElementById("m-bat");
  if (mBat) mBat.textContent = has ? `${pct}%` : "--%";
  const mChg = document.getElementById("m-chg");
  if (mChg) mChg.textContent = bat.charging ? "⚡ 充电中" : "手环";
  const circ = 2 * Math.PI * 38;
  const arc = document.getElementById("bat-ring-arc");
  if (arc) arc.style.strokeDashoffset = String(circ * (1 - (has ? pct : 0) / 100));
  const sbVal = document.getElementById("sb-bat-val");
  if (sbVal) sbVal.textContent = has ? `${pct}%` : "--%";
  const sbFill = document.getElementById("sb-bat-fill");
  if (sbFill) sbFill.style.width = `${has ? pct : 0}%`;
  const sbChg = document.getElementById("sb-chg-tag");
  if (sbChg) sbChg.classList.toggle("hidden", !bat.charging);
}

export function applyStatsUI(s) {
  if (!s) return;
  const mSteps = document.getElementById("m-steps");
  if (mSteps) mSteps.textContent = s.steps != null ? Number(s.steps).toLocaleString() : "--";
  const wbSteps = document.getElementById("wb-strip-steps");
  if (wbSteps && s.steps != null) wbSteps.textContent = `${Number(s.steps).toLocaleString()} 步`;
  const mHr = document.getElementById("m-hr");
  if (mHr) mHr.textContent = s.heart_rate_bpm ? `${s.heart_rate_bpm}` : "--";
}

export function applyWeatherUI(w) {
  if (!w || !w.current) return;
  const wCity = document.getElementById("w-city");
  if (wCity) wCity.textContent = w.city || "Beijing";
  const wTemp = document.getElementById("w-temp");
  if (wTemp) wTemp.textContent = `${w.current.temp_c ?? "--"}°C`;
  const wCond = document.getElementById("w-cond");
  if (wCond) wCond.textContent = w.current.condition_text || "多云";
  const wMeta = document.getElementById("w-meta");
  if (wMeta) wMeta.textContent = `湿度 ${w.current.humidity ?? "--"}% · 更新 ${(w.fetched_at || "").slice(11, 16)}`;
}

export async function loadWeather() {
  try {
    const d = await api("/api/band/weather");
    const wCity = document.getElementById("w-city");
    if (d.city && wCity) wCity.textContent = d.city;
    if (d.weather) applyWeatherUI(d.weather);
  } catch (_) {}
}

export async function syncWeatherNow(btn = null, onLogs) {
  await withBtn(btn, "同步中...", async () => {
    try {
      const city = (document.getElementById("cfg-w-city").value || "").trim() || undefined;
      const d = await api("/api/band/weather/sync", { method: "POST", body: JSON.stringify(city ? { city } : {}) });
      if (d.weather) applyWeatherUI(d.weather);
      showToast(`表盘天气已更新：${d.weather?.city} ${d.weather?.current?.temp_c}°C`, "ok");
      onLogs?.();
    } catch (e) {
      showToast("天气同步失败: " + e.message, "err");
    }
  });
}

export async function autoLocateWeather(btn = null, onLogs) {
  await withBtn(btn, "定位中...", async () => {
    try {
      const d = await api("/api/band/weather/auto-locate", { method: "POST" });
      if (d.weather) applyWeatherUI(d.weather);
      if (d.location?.city) document.getElementById("cfg-w-city").value = d.location.city;
      showToast(`已自动定位到 ${d.location?.city || "--"} 并同步表盘天气`, "ok");
      onLogs?.();
    } catch (e) {
      showToast("自动定位失败: " + e.message, "err");
    }
  });
}

export function markSceneButtons(scene) {
  document.querySelectorAll("#scene-pills .scene-btn").forEach((b) =>
    b.classList.toggle("active", b.dataset.scene === scene),
  );
}

export async function applyScene(scene, btn, hooks = {}) {
  await withBtn(btn, null, async () => {
    try {
      const d = await api("/api/scenes/apply", { method: "POST", body: JSON.stringify({ scene }) });
      markSceneButtons(scene);
      const names = { deep_focus: "深度冲刺", daily: "日常办公", rest: "午休勿扰" };
      showToast(
        `已切换至「${names[scene] || scene}」${(d.actions || []).length ? "：" + d.actions.join("，") : ""}`,
        "ok",
      );
      hooks.refreshAllLight?.();
      hooks.loadMonitorConfig?.();
      hooks.syncAllBand?.(true);
    } catch (e) {
      showToast("切换场景失败: " + e.message, "err");
    }
  });
}

export async function runNlCommand(hooks = {}) {
  const inp = document.getElementById("cmd-input");
  const text = inp.value.trim();
  if (!text) return;
  const btn = document.getElementById("cmd-send-btn");
  await withBtn(btn, "执行中...", async () => {
    try {
      const d = await api("/api/agent/command", { method: "POST", body: JSON.stringify({ text }) });
      document.getElementById("cmd-reply-text").textContent = d.reply || "已执行";
      document.getElementById("cmd-reply-bar").classList.remove("hidden");
      inp.value = "";
      showToast(d.reply || "指令执行成功", "ok");
      hooks.refreshAllLight?.();
    } catch (e) {
      showToast("执行失败: " + e.message, "err");
    }
  });
}

export async function triggerVibrate(btn) {
  await withBtn(btn, "...", async () => {
    try {
      await api("/api/band/vibrate", { method: "POST", body: JSON.stringify({ duration_sec: 1.8 }) });
      showToast("手环已震动提示", "ok");
    } catch (e) {
      showToast("震动失败: " + e.message, "err");
    }
  });
}

export async function disconnectBand(btn) {
  await withBtn(btn, "断开中...", async () => {
    try {
      await api("/api/band/disconnect", { method: "POST" });
      showToast("已释放手环连接", "ok");
      refreshHealth();
    } catch (e) {
      showToast("释放失败: " + e.message, "err");
    }
  });
}

export async function toggleDnd(enabled) {
  try {
    await api("/api/band/dnd", { method: "PUT", body: JSON.stringify({ enabled }) });
    showToast(enabled ? "已开启手环勿扰" : "已关闭手环勿扰", "ok");
  } catch (e) {
    document.getElementById("dnd-toggle").checked = !enabled;
    showToast("设置勿扰失败: " + e.message, "err");
  }
}

export async function toggleScreenOn(enabled) {
  try {
    await api("/api/band/screen-on", { method: "PUT", body: JSON.stringify({ enabled }) });
    showToast("亮屏设置已更新", "ok");
  } catch (e) {
    showToast("设置失败: " + e.message, "err");
  }
}

export async function toggleOffWristNotif(allowOffWrist) {
  try {
    await api("/api/band/notif-settings", {
      method: "PUT",
      body: JSON.stringify({
        wake_screen: document.getElementById("screen-on-toggle").checked,
        only_when_worn: !allowOffWrist,
        only_when_phone_locked: false,
      }),
    });
    showToast(allowOffWrist ? "已允许离腕显示通知" : "已恢复佩戴时显示通知", "ok");
  } catch (e) {
    showToast("设置失败: " + e.message, "err");
  }
}

export async function sendQuickNotify(btn) {
  const inp = document.getElementById("quick-msg");
  const msg = inp.value.trim();
  if (!msg) return showToast("请输入要推送的提醒内容", "err");
  const level = document.getElementById("quick-lvl").value;
  await withBtn(btn, "发送中...", async () => {
    try {
      await api("/api/band/notify", {
        method: "POST",
        body: JSON.stringify({ title: "Person Evoke", message: msg, level }),
      });
      inp.value = "";
      showToast("消息已推送到手环屏幕", "ok");
    } catch (e) {
      showToast("推送失败: " + e.message, "err");
    }
  });
}

export async function pushMusicHud(btn, onLogs) {
  await withBtn(btn, "下发中...", async () => {
    try {
      const body = {
        state: Number(document.getElementById("hud-state").value),
        track: document.getElementById("hud-track").value.trim() || "深度专注中",
        artist: document.getElementById("hud-artist").value.trim() || "Person Evoke",
        volume: Number(document.getElementById("hud-vol").value || 80),
        notify_screen: document.getElementById("hud-notify-screen").checked,
      };
      await api("/api/band/music-hud", { method: "POST", body: JSON.stringify(body) });
      showToast(
        body.notify_screen
          ? "已更新手环音乐屏，并亮屏提示查看"
          : "已下发手环音乐屏（打开手环「音乐」即可查看与控键）",
        "ok",
      );
      onLogs?.();
    } catch (e) {
      showToast("下发音乐 HUD 失败: " + e.message, "err");
    }
  });
}

export async function loadAgentBriefing(btn = null) {
  await withBtn(btn, "生成中...", async () => {
    try {
      const d = await api("/api/agent/briefing");
      const bt = document.getElementById("briefing-time");
      if (bt) bt.textContent = "更新于 " + ((d.generated_at || "").slice(11, 19) || "--:--:--");
      const bs = document.getElementById("briefing-summary");
      if (bs) bs.textContent = d.summary_line || "暂无状态简报";
      const br = document.getElementById("briefing-rec");
      if (br) br.textContent = "建议：" + (d.recommendation || "保持节奏");
      const bp = document.getElementById("briefing-pills");
      if (bp) {
        const pills = [
          `电量 ${d.battery_percent ?? "--"}%${d.charging ? "⚡" : ""}`,
          `步数 ${d.steps ?? "--"}`,
          `专注率 ${d.focus_ratio_percent == null ? "暂无数据" : d.focus_ratio_percent + "%"}`,
          `待办 ${d.pending_tasks_count ?? 0}${d.overdue_tasks_count ? ` (逾期${d.overdue_tasks_count})` : ""}`,
        ];
        if (d.current_mac_app && d.current_mac_app.display_label) pills.push(`Mac: ${d.current_mac_app.display_label}`);
        if (d.next_event && d.next_event.title) pills.push(`下个日程: ${d.next_event.title}`);
        bp.innerHTML = pills.map((p) => `<span class="chip">${escapeHtml(p)}</span>`).join("");
      }
      if (d.active_scene) markSceneButtons(d.active_scene);
      if (btn) showToast("AI 状态简报已更新", "ok");
    } catch (e) {
      if (btn) showToast("刷新简报失败: " + e.message, "err");
    }
  });
}

export async function pushAgentBriefing(btn, onLogs) {
  await withBtn(btn, "推送中...", async () => {
    try {
      const d = await api("/api/agent/briefing/push", { method: "POST" });
      if (d.briefing) {
        const bs = document.getElementById("briefing-summary");
        if (bs) bs.textContent = d.briefing.summary_line || "";
        const br = document.getElementById("briefing-rec");
        if (br) br.textContent = "建议：" + (d.briefing.recommendation || "");
      }
      showToast("今日状态简报已震动推送至手环！", "ok");
      onLogs?.();
    } catch (e) {
      showToast("推送简报失败: " + e.message, "err");
    }
  });
}

export function setFocusPreset(mins, btn) {
  state.focusPresetMin = mins;
  document.querySelectorAll("#focus-preset-seg .seg-btn").forEach((b) => {
    b.classList.toggle("active", b === btn);
    b.classList.toggle("amber", b === btn);
    b.setAttribute("aria-pressed", String(b === btn));
  });
  if (!state.activeFocus) {
    document.getElementById("focus-timer-text").textContent = `${String(mins).padStart(2, "0")}:00`;
  }
}

export function renderActiveFocusUI() {
  const f = state.activeFocus;
  const idle = document.getElementById("focus-idle-pane");
  const act = document.getElementById("focus-active-pane");
  const banner = document.getElementById("focus-checkin-alert");
  const arc = document.getElementById("focus-ring-arc");
  const circ = 2 * Math.PI * 74;
  if (!f) {
    idle.classList.remove("hidden");
    act.classList.add("hidden");
    banner.classList.add("hidden");
    document.getElementById("focus-timer-text").textContent = `${String(state.focusPresetMin).padStart(2, "0")}:00`;
    document.getElementById("focus-ring-sub").textContent = "准备就绪";
    arc.style.strokeDashoffset = "0";
    arc.setAttribute("stroke", "#f59e0b");
    document.getElementById("home-hero-stage")?.classList.remove("state-focusing");
    document.getElementById("home-nonfocus-sections")?.classList.remove("hidden");
    return;
  }
  idle.classList.add("hidden");
  act.classList.remove("hidden");
  document.getElementById("home-hero-stage")?.classList.add("state-focusing");
  document.getElementById("home-nonfocus-sections")?.classList.add("hidden");
  const tot = Math.max(60, f.planned_minutes * 60);
  const rem = f.remaining_seconds ?? 0;
  document.getElementById("focus-timer-text").textContent = fmtCountdown(rem);
  document.getElementById("focus-ring-sub").textContent = f.checkin_pending ? "等待打卡!" : `共 ${f.planned_minutes}m`;
  arc.style.strokeDashoffset = String(circ * (1 - Math.min(1, rem / tot)));
  arc.setAttribute("stroke", f.checkin_pending ? "#f43f5e" : "#10b981");
  document.getElementById("focus-active-title").textContent = f.title;
  document.getElementById("focus-active-strict").textContent = STRICT_TEXT[f.strictness] || f.strictness;
  const delivEl = document.getElementById("focus-active-deliverable");
  if (delivEl) {
    delivEl.textContent = f.deliverable ? `产出目标：${f.deliverable}` : "";
    delivEl.classList.toggle("hidden", !f.deliverable);
  }
  document.getElementById("focus-active-meta").textContent =
    `距下次打卡 ${f.next_checkin_in_seconds != null ? fmtCountdown(f.next_checkin_in_seconds) : "--"} · 漏打卡 ${f.missed_checkins} 次`;
  if (f.checkin_pending) {
    banner.classList.remove("hidden");
    banner.classList.toggle("danger", f.missed_checkins > 0);
    document.getElementById("checkin-alert-sub").textContent =
      "手环已震动提醒！在网页点打卡，或在手环音乐界面按「播放」即可确认。";
  } else {
    banner.classList.add("hidden");
  }
}

export async function loadStudyFocus() {
  try {
    const d = await api("/api/study/focus");
    state.activeFocus = d.active;
    renderActiveFocusUI();
  } catch (_) {}
}

export async function startFocus(btn = null, taskId = null, taskTitle = null, mins = null, strict = null, hooks = {}) {
  await withBtn(btn, "启动中...", async () => {
    try {
      const title = taskTitle || document.getElementById("focus-title").value.trim() || "深度专注学习";
      const planned = mins || state.focusPresetMin || 25;
      const strictness = strict || document.getElementById("focus-strict-sel").value;
      await api("/api/study/focus/start", {
        method: "POST",
        body: JSON.stringify({
          task_id: taskId,
          title,
          planned_minutes: planned,
          checkin_interval_min: Math.min(20, Math.max(5, Math.floor(planned / 2))),
          grace_minutes: 3,
          strictness,
        }),
      });
      showToast(`专注「${title}」已开始 (${planned}m)`, "ok");
      await loadStudyFocus();
      hooks.loadStudyTasks?.();
      refreshHealth();
      hooks.switchTab?.("home");
    } catch (e) {
      showToast("启动失败: " + e.message, "err");
    }
  });
}

export async function checkinFocus(btn) {
  await withBtn(btn, "打卡中...", async () => {
    try {
      await api("/api/study/focus/checkin", { method: "POST" });
      showToast("已确认专注打卡！", "ok");
      loadStudyFocus();
    } catch (e) {
      showToast("打卡失败: " + e.message, "err");
    }
  });
}

export async function extendFocusNow(btn) {
  await withBtn(btn, null, async () => {
    try {
      const d = await api("/api/agent/command", { method: "POST", body: JSON.stringify({ text: "延长5分钟" }) });
      showToast(d.reply || "已延长 5 分钟", "ok");
      loadStudyFocus();
    } catch (e) {
      showToast("延长失败: " + e.message, "err");
    }
  });
}

export async function stopFocus(status, markDone, btn, hooks = {}) {
  await withBtn(btn, null, async () => {
    try {
      await api("/api/study/focus/stop", {
        method: "POST",
        body: JSON.stringify({ status, mark_task_completed: markDone }),
      });
      showToast(status === "completed" ? "本次专注已完成！" : "已中止本次专注", "ok");
      loadStudyFocus();
      hooks.loadStudyTasks?.();
      refreshHealth();
    } catch (e) {
      showToast("操作失败: " + e.message, "err");
    }
  });
}

export function renderHomeTimeline(computeLiveStates) {
  renderAgenda();
  const live = computeLiveStates(state.scheduleItems);
  const today = todayDateStr();
  const now = new Date().toTimeString().slice(0,5);
  const items = [];
  for (const t of state.tasks.values()) {
    const expired = t.deadline?.startsWith(today) && t.deadline.slice(11,16) < now;
    if (t.status !== "completed" && taskDay(t) === today && !expired) {
      items.push({
        kind: "task",
        id: t.id,
        badge: t.status === "overdue" ? "已逾期" : "待办",
        cls: t.status === "overdue" ? "err" : "warn",
        title: t.title,
        sub: `${t.planned_minutes}m · ${t.deadline ? t.deadline.slice(5, 16) : "今日"}`,
        sort: t.scheduled_time?.slice(11,16) || t.deadline?.slice(11,16) || "99:99",
        rowCls: "",
        stateBadge: "",
      });
    }
  }
  for (const s of state.scheduleItems) {
    if (!matchesDayOffset(s)) continue;
    const info = live.byUid.get(s.uid);
    const st = info ? info.status : "";
    if (st === "done") continue;
    const rowCls = st === "now" ? "sched-now" : (st === "next" ? "sched-next" : "");
    const stateBadge = st === "now"
      ? `<span class="chip ok"><span class="dot ok" style="width:6px;height:6px;"></span>进行中·剩${fmtMinutesCountdown(info.remainMin)}</span>`
      : (st === "next" ? `<span class="chip warn">⏭ 下一个·${info.isTomorrow ? "明日" : fmtMinutesCountdown(info.waitMin) + "后"}</span>` : "");
    if (s.kind === "event") {
      items.push({
        kind: "cal",
        id: s.id,
        badge: "日历",
        cls: st === "now" ? "ok" : (st === "next" ? "warn" : "blue"),
        title: s.title,
        sub: (s.start_time || "").slice(5, 16),
        sort: s.time || "99:99",
        rowCls,
        stateBadge,
      });
    } else {
      const range = s.end_time ? `${s.time}-${s.end_time}` : s.time;
      items.push({
        kind: "rt",
        id: s.id,
        badge: range,
        cls: st === "now" ? "ok" : (st === "next" ? "warn" : (s.sync_alarm ? "amber" : "")),
        title: s.title,
        sub: `${MODE_TEXT[s.mode] || s.mode}${s.sync_alarm ? " · 🔔闹钟" : ""}`,
        sort: s.time || "99:99",
        rowCls,
        stateBadge,
      });
    }
  }
  items.sort((a, b) => a.sort.localeCompare(b.sort));
  const el = document.getElementById("home-timeline");
  if (!el) return;
  el.innerHTML = items.slice(0, 12).map((it) => `
    <div class="feed-item ${it.rowCls}">
      <div class="feed-left">
        <span class="chip ${it.cls}">${escapeHtml(it.badge)}</span>
        ${it.stateBadge}
        <strong style="white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${escapeHtml(it.title)}</strong>
        <span class="feed-detail">${escapeHtml(it.sub)}</span>
      </div>

    </div>`).join("") || `<div class="empty-state">今天没有接下来的安排</div>`;
}

export async function loadWorkbench() {
  try {
    const d = await api("/api/workbench");
    state.workbench = d;
    renderWorkbenchUI();
  } catch (_) {}
}

export function renderWorkbenchUI() {
  const wb = state.workbench;
  if (!wb) return;
  renderDay();
  if (!wb.active_focus) document.getElementById("nav-pill-study").textContent = String(wb.all_pending_count ?? 0);
  const en = wb.energy || {};
  const cp = wb.core_progress || {};
  const ns = wb.north_star;
  const review = wb.latest_review;
  const tip = review?.source==="ai_mcp" && review.review_date===wb.date ? review.suggestions?.[0] : "";
  document.getElementById("today-coach").classList.toggle("hidden",!tip);
  document.getElementById("today-coach-tip").textContent=tip || "";
  document.getElementById("today-coach-label").textContent="Agent 建议 · "+(review?.updated_at?.slice(11,16) || "");
  document.getElementById("rail-review").textContent=review?.review_date ? review.review_date.slice(5).replace("-"," / ")+"　"+review.updated_at.slice(11,16) : "查看复盘记录";
  document.getElementById("rail-next").textContent=review?.next_core_task || review?.summary_md || "";
  const bal = wb.output_balance || {};
  const stage = document.getElementById("home-hero-stage");

  // 1. North Star Goal Strip
  const nsBar = document.getElementById("home-north-star");
  if (nsBar) {
    nsBar.firstElementChild.classList.toggle("hidden", !ns);
    if (ns) {
      document.getElementById("ns-title").textContent = (state.goals || []).filter(g=>g.kind==="long_term" && g.status==="active").reverse().map(g=>g.title).join(" · ") || ns.title;
      const warnEl = document.getElementById("ns-warning");
      if (ns.worst_case_warning) {
        warnEl.textContent = `底线警示：${ns.worst_case_warning}`;
        warnEl.classList.remove("hidden");
      } else {
        warnEl.classList.add("hidden");
      }
    } else {
      document.getElementById("ns-title").textContent = "尚未设置";
      document.getElementById("ns-warning")?.classList.add("hidden");
    }
  }

  // 2. State Pill & Stage Class
  const wbState = wb.workbench_state || "ready";
  const badgeEl = document.getElementById("wb-state-badge");
  const modeMap = {
    ready: ["待开始", "warn"],
    focusing: ["专注中", "ok"],
    recovery: ["低精力模式", "indigo"],
    free_or_evening: [wb.sub_mode === "evening_review" ? "晚间复盘" : "自由时间", "ok"],
  };
  const [bTxt, bCls] = modeMap[wbState] || modeMap.ready;
  if (badgeEl) {
    badgeEl.textContent = bTxt;
    badgeEl.className = `chip ${bCls}`;
  }
  if (stage) {
    stage.classList.toggle("state-focusing", wbState === "focusing");
    stage.classList.toggle("state-recovery", wbState === "recovery");
    stage.classList.toggle("state-free", wbState === "free_or_evening");
  }

  // Energy & Core 1h Progress
  const enScoreEl = document.getElementById("wb-energy-score");
  if (enScoreEl) enScoreEl.textContent = en.sleep_minutes && en.energy_score != null ? String(en.energy_score) : "--";
  const enSubEl = document.getElementById("wb-energy-sub");
  if (enSubEl) enSubEl.textContent = en.sleep_minutes ? "深睡 " + en.deep_minutes + " 分钟" : "等待睡眠记录";

  const cpText = document.getElementById("wb-core-prog-text");
  if (cpText) cpText.textContent = `${cp.done_minutes ?? 0} / ${cp.target_minutes ?? 60} min`;
  const cpFill = document.getElementById("wb-core-prog-fill");
  if (cpFill) cpFill.style.width = `${Math.min(100, cp.percent ?? 0)}%`;

  // 3. Switch Contextual Hero Panes (when not actively focusing)
  const readyPane = document.getElementById("wb-pane-ready");
  const recPane = document.getElementById("wb-pane-recovery");
  const freePane = document.getElementById("wb-pane-free");

  if (wbState === "focusing") {
    readyPane?.classList.add("hidden");
    recPane?.classList.add("hidden");
    freePane?.classList.add("hidden");
  } else if (wbState === "recovery") {
    readyPane?.classList.add("hidden");
    recPane?.classList.remove("hidden");
    freePane?.classList.add("hidden");
    const recMsg = document.getElementById("wb-recovery-msg");
    if (recMsg) recMsg.textContent = en.recovery_suggestion || "今日状态偏低，先保住节奏，只保留 1 项轻松恢复任务。";
  } else if (wbState === "free_or_evening") {
    readyPane?.classList.add("hidden");
    recPane?.classList.add("hidden");
    freePane?.classList.remove("hidden");
    const fTitle = document.getElementById("wb-free-title");
    const fSub = document.getElementById("wb-free-sub");
    if (wb.sub_mode === "evening_review") {
      if (fTitle) fTitle.textContent = "晚间回顾";
      if (fSub) fSub.textContent = `今日核心专注 ${cp.done_minutes ?? 0} 分钟，精力分 ${en.energy_score ?? "--"}。`;
    } else {
      if (fTitle) fTitle.textContent = "今日核心任务已达成 · 自由支配时间";
      if (fSub) fSub.textContent = `分心提醒已自动关闭（已完成 ${cp.done_minutes ?? 0} 分钟核心专注），可安心阅读、娱乐或休息。`;
    }
  } else {
    readyPane?.classList.remove("hidden");
    recPane?.classList.add("hidden");
    freePane?.classList.add("hidden");
  }

  renderScreenActivity(wb);

  // 4. Distraction 3-Choice Prompt Banner & Rest Indicator
  const dpBanner = document.getElementById("wb-distract-banner");
  if (dpBanner) {
    if (wb.pending_distraction_prompt) {
      dpBanner.classList.remove("hidden");
      document.getElementById("wb-distract-app").textContent =
        `在 ${wb.pending_distraction_prompt.app_or_domain || "非工作页面"} 停留较久，当前为什么停下来？`;
    } else {
      dpBanner.classList.add("hidden");
    }
  }
  const restBadge = document.getElementById("wb-rest-badge");
  if (restBadge) {
    if ((wb.rest_remaining_sec || 0) > 0) {
      restBadge.classList.remove("hidden");
      restBadge.textContent = `休息免打扰 · 剩 ${Math.ceil(wb.rest_remaining_sec / 60)}m`;
    } else {
      restBadge.classList.add("hidden");
    }
  }

  // 5. Today Priority Top-3 Tasks Card
  const topListEl = document.getElementById("wb-top-tasks-list");
  if (topListEl) {
    const list = wb.top_tasks || [];
    topListEl.innerHTML = list.map((t, idx) => {
      const seen = wb.screen_activities?.find(a => a.kind === t.activity_kind);
      const evidence = seen ? `${seen.active ? "正在进行" : "今天做过"} · ${seen.label}累计 ${activityTime(seen.seconds)}` : "暂无匹配的前台记录";
      return `
      <div class="row-card ${idx === 0 ? "accent-left" : ""}">
        <div style="min-width:0;flex:1;">
          <div class="row" style="gap:6px;">
            <span class="chip ${idx === 0 ? "blue" : ""}">${idx === 0 ? "今日核心" : "重点"}</span>
            <strong>${escapeHtml(t.title)}</strong>
            ${t.project_title ? `<span class="chip indigo">${escapeHtml(t.project_title)}</span>` : ""}
          </div>
          <div class="card-sub" style="margin-top:4px;">
            计划 ${t.planned_minutes} 分钟 · ${escapeHtml(evidence)}
          </div>
        </div>
      </div>
    `; }).join("") || `<div class="empty-state" style="padding:14px;">今天还没有安排重点任务</div>`;
  }

  // 6. Output Balance / Review Tip Banner inside AI Card
  const aiNudgeEl = document.getElementById("wb-output-nudge");
  if (aiNudgeEl) {
    if (bal.needs_public_release_nudge) {
      aiNudgeEl.textContent = bal.nudge_message;
      aiNudgeEl.classList.remove("hidden");
    } else if (wb.latest_review && wb.latest_review.summary_md) {
      aiNudgeEl.textContent = `最近复盘摘要：${wb.latest_review.summary_md.slice(0, 120)}`;
      aiNudgeEl.classList.remove("hidden");
    } else {
      aiNudgeEl.classList.add("hidden");
    }
  }
}

export async function startMicroEightMin(btn, taskId = null) {
  await withBtn(btn, "启动中...", async () => {
    try {
      const d = await api("/api/workbench/micro-start", {
        method: "POST",
        body: JSON.stringify({ task_id: taskId, minutes: 8, enable_dnd: true }),
      });
      showToast(`8 分钟起步已开始：${d.step || "先动起来"}`, "ok");
      await loadStudyFocus();
      await loadWorkbench();
      refreshHealth();
    } catch (e) {
      showToast("启动失败: " + e.message, "err");
    }
  });
}

export async function continueOneHourFocus(btn) {
  await withBtn(btn, "开启中...", async () => {
    try {
      const wb = state.workbench;
      const top = wb && wb.top_tasks && wb.top_tasks[0];
      await api("/api/study/focus/start", {
        method: "POST",
        body: JSON.stringify({
          task_id: top ? top.id : null,
          title: top ? top.title : "1 小时核心专注",
          planned_minutes: 60,
          checkin_interval_min: 25,
          grace_minutes: 3,
          strictness: "normal",
          session_kind: "focus",
        }),
      });
      showToast("已顺势进入 1 小时核心专注", "ok");
      await loadStudyFocus();
      await loadWorkbench();
    } catch (e) {
      showToast("开启失败: " + e.message, "err");
    }
  });
}

export async function acceptRecoveryPlan(btn) {
  await withBtn(btn, "调整中...", async () => {
    try {
      const d = await api("/api/workbench/recovery-accept", {
        method: "POST",
        body: JSON.stringify({ postpone_heavy: true }),
      });
      showToast(`已切换减负模式：顺延 ${d.postponed_count ?? 0} 项重任务，保住节奏`, "ok");
      await loadWorkbench();
      refreshHealth();
    } catch (e) {
      showToast("调整失败: " + e.message, "err");
    }
  });
}

export async function toggleWorkbenchMode(mode) {
  try {
    const d = await api("/api/workbench/mode", { method: "POST", body: JSON.stringify({ mode }) });
    state.workbench = d;
    renderWorkbenchUI();
    showToast(mode === "recovery" ? "已切换为低精力保底视图" : "已恢复正常专注视图", "ok");
  } catch (e) {
    showToast("切换失败: " + e.message, "err");
  }
}

export async function submitDistractionChoice(choice, btn = null) {
  await withBtn(btn, "...", async () => {
    try {
      const d = await api("/api/workbench/distraction-choice", {
        method: "POST",
        body: JSON.stringify({ choice }),
      });
      showToast(d.message || "已记录", "ok");
      if (choice === "stuck") {
        openStuckHelpModal({ app_or_domain: state.workbench?.pending_distraction_prompt?.app_or_domain || "" });
      }
      await loadWorkbench();
    } catch (e) {
      showToast("操作失败: " + e.message, "err");
    }
  });
}

export function openStuckHelpModal(info = {}) {
  const el = document.getElementById("stuck-context-tip");
  if (el) {
    el.textContent = info.app_or_domain
      ? `刚停留在 ${info.app_or_domain}，把当前任务拆成更小的 8 分钟动作吧：`
      : "把当前卡住的任务再拆小一步，只要 8 分钟就能继续：";
  }
  const top = state.workbench?.top_tasks?.[0];
  const inp = document.getElementById("stuck-next-step-input");
  if (inp) inp.value = top?.first_step_8m || "";
  document.getElementById("modal-stuck-help")?.classList.remove("hidden");
}

export async function startStuckMicroStep(btn) {
  const step = document.getElementById("stuck-next-step-input")?.value.trim() || "只完成眼前最小的一小步";
  document.getElementById("modal-stuck-help")?.classList.add("hidden");
  await withBtn(btn, "启动中...", async () => {
    try {
      const top = state.workbench?.top_tasks?.[0];
      await api("/api/workbench/micro-start", {
        method: "POST",
        body: JSON.stringify({ task_id: top?.id || null, first_step: step, minutes: 8, enable_dnd: true }),
      });
      showToast("已用新拆解的 8 分钟步骤重启专注！", "ok");
      await loadStudyFocus();
      await loadWorkbench();
    } catch (e) {
      showToast("启动失败: " + e.message, "err");
    }
  });
}
