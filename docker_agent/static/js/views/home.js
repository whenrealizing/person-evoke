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
      document.getElementById("sb-band-text").textContent = d.band_connected ? "手环常连在线" : "手环未连接";
      document.getElementById("sb-time").textContent = (d.local_time || "").slice(11) || "--:--:--";
      const sp = document.getElementById("nav-pill-study");
      sp.textContent = d.active_focus ? "专注中" : String(d.study_pending_count ?? 0);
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
  document.getElementById("m-bat").textContent = has ? `${pct}%` : "--%";
  document.getElementById("m-chg").textContent = bat.charging ? "⚡ 充电中" : "手环";
  const circ = 2 * Math.PI * 38;
  document.getElementById("bat-ring-arc").style.strokeDashoffset = String(circ * (1 - (has ? pct : 0) / 100));
  document.getElementById("sb-bat-val").textContent = has ? `${pct}%` : "--%";
  document.getElementById("sb-bat-fill").style.width = `${has ? pct : 0}%`;
  document.getElementById("sb-chg-tag").classList.toggle("hidden", !bat.charging);
}

export function applyStatsUI(s) {
  if (!s) return;
  document.getElementById("m-steps").textContent = s.steps ?? "--";
  document.getElementById("m-hr").textContent = s.heart_rate_bpm ? `${s.heart_rate_bpm}` : "--";
}

export function applyWeatherUI(w) {
  if (!w || !w.current) return;
  document.getElementById("w-city").textContent = w.city || "Beijing";
  document.getElementById("w-temp").textContent = `${w.current.temp_c ?? "--"}°C`;
  document.getElementById("w-cond").textContent = w.current.condition_text || "多云";
  document.getElementById("w-meta").textContent = `湿度 ${w.current.humidity ?? "--"}% · 更新 ${(w.fetched_at || "").slice(11, 16)}`;
}

export async function loadWeather() {
  try {
    const d = await api("/api/band/weather");
    if (d.city) document.getElementById("w-city").textContent = d.city;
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
      document.getElementById("briefing-time").textContent =
        "更新于 " + ((d.generated_at || "").slice(11, 19) || "--:--:--");
      document.getElementById("briefing-summary").textContent = d.summary_line || "暂无状态简报";
      document.getElementById("briefing-rec").textContent = "建议：" + (d.recommendation || "保持节奏");
      const pills = [
        `电量 ${d.battery_percent ?? "--"}%${d.charging ? "⚡" : ""}`,
        `步数 ${d.steps ?? "--"}`,
        `专注率 ${d.focus_ratio_percent ?? "--"}%`,
        `待办 ${d.pending_tasks_count ?? 0}${d.overdue_tasks_count ? ` (逾期${d.overdue_tasks_count})` : ""}`,
      ];
      if (d.current_mac_app && d.current_mac_app.display_label) pills.push(`Mac: ${d.current_mac_app.display_label}`);
      if (d.next_event && d.next_event.title) pills.push(`下个日程: ${d.next_event.title}`);
      document.getElementById("briefing-pills").innerHTML = pills.map((p) => `<span class="chip">${escapeHtml(p)}</span>`).join("");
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
        document.getElementById("briefing-summary").textContent = d.briefing.summary_line || "";
        document.getElementById("briefing-rec").textContent = "建议：" + (d.briefing.recommendation || "");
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
    return;
  }
  idle.classList.add("hidden");
  act.classList.remove("hidden");
  const tot = Math.max(60, f.planned_minutes * 60);
  const rem = f.remaining_seconds ?? 0;
  document.getElementById("focus-timer-text").textContent = fmtCountdown(rem);
  document.getElementById("focus-ring-sub").textContent = f.checkin_pending ? "等待打卡!" : `共 ${f.planned_minutes}m`;
  arc.style.strokeDashoffset = String(circ * (1 - Math.min(1, rem / tot)));
  arc.setAttribute("stroke", f.checkin_pending ? "#f43f5e" : "#10b981");
  document.getElementById("focus-active-title").textContent = f.title;
  document.getElementById("focus-active-strict").textContent = STRICT_TEXT[f.strictness] || f.strictness;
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
  const live = computeLiveStates(state.scheduleItems);
  const items = [];
  for (const t of state.tasks.values()) {
    if (t.status !== "completed") {
      items.push({
        kind: "task",
        id: t.id,
        badge: t.status === "overdue" ? "已逾期" : "待办",
        cls: t.status === "overdue" ? "err" : "warn",
        title: t.title,
        sub: `${t.planned_minutes}m · ${t.deadline ? t.deadline.slice(5, 16) : "今日"}`,
        sort: t.deadline || "00:00",
        rowCls: "",
        stateBadge: "",
      });
    }
  }
  for (const s of state.scheduleItems) {
    if (!s.enabled) continue;
    const info = live.byUid.get(s.uid);
    const st = info ? info.status : "";
    const rowCls = st === "now" ? "sched-now" : (st === "next" ? "sched-next" : (st === "done" ? "sched-done" : ""));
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
        sort: s.start_time || "99:99",
        rowCls,
        stateBadge,
      });
    } else if (s.kind === "recurring") {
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
      ${it.kind === "task" ? `<div class="row" style="gap:4px;"><button class="btn btn-sm btn-primary" onclick="startTaskFocus(${it.id}, this)">专注</button><button class="btn btn-sm btn-ok" onclick="completeStudyTask(${it.id})">✓</button></div>` : ""}
    </div>`).join("") || `<div class="empty-state">今日暂无待办或定时安排，可直接用上方指挥框新建</div>`;
}
