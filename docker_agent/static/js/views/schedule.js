import { taskDay } from "./day.js";
import {
  api,
  closeModal,
  escapeHtml,
  fmtMinutesCountdown,
  openModal,
  parseTimeMin,
  showToast,
  toDatetimeLocalVal,
  todayDateStr,
  withBtn,
} from "../api.js";
import { MODE_TEXT, TEMPLATES, state } from "../store.js";

export function initWeekdayPills() {
  const wrap = document.getElementById("sched-wd-pills");
  if (!wrap) return;
  wrap.innerHTML = [["一", 1], ["二", 2], ["三", 4], ["四", 8], ["五", 16], ["六", 32], ["日", 64]].map(([n, b]) =>
    `<label class="wd-pill"><input type="checkbox" value="${b}" onchange="this.parentElement.classList.toggle('checked', this.checked)" />${n}</label>`,
  ).join("");
}

export function toggleSchedWeekdayBox() {
  document.getElementById("sched-wd-wrap").classList.toggle(
    "hidden",
    document.getElementById("sched-mode").value !== "custom",
  );
}

export function onSchedKindChange() {
  const k = document.getElementById("sched-kind").value;
  document.getElementById("sched-recurring-fields").classList.toggle("hidden", k !== "recurring");
  document.getElementById("sched-event-fields").classList.toggle("hidden", k !== "event");
}

export function setScheduleFilter(f) {
  state.scheduleFilter = f || "all";
  document.querySelectorAll("#sched-filter-seg .seg-btn").forEach((b) => {
    const active = b.dataset.filter === state.scheduleFilter;
    b.classList.toggle("active", active);
    b.classList.toggle("amber", active);
  });
  renderUnifiedSchedule();
}

export function switchSchedSub(sub) {
  const map = { alarms: "alarm", calendar: "event", routines: "recurring" };
  setScheduleFilter(map[sub] || "all");
}

export function matchesDayOffset(it, dayOffset = 0) {
  if (!it.enabled) return false;
  const d = new Date();
  d.setDate(d.getDate() + dayOffset);
  const p = (n) => String(n).padStart(2, "0");
  const dStr = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  if (it.kind === "event" || it.kind === "band_reminder") {
    return (it.date || (it.start_time || "").slice(0, 10)) === dStr;
  }
  if (dayOffset > 0 && it.mode === "once") return false;
  const wd = (d.getDay() + 6) % 7;
  if (it.mode === "everyday" || it.mode === "once") return true;
  if (it.mode === "workday" || it.mode === "mon_to_fri") return wd < 5;
  if (it.mode === "weekend") return wd >= 5;
  if (it.mode === "custom") return !it.week_days || !!(it.week_days & (1 << wd));
  return true;
}

export function computeScheduleLiveStates(items) {
  const now = new Date();
  const nowMin = now.getHours() * 60 + now.getMinutes();
  const byUid = new Map();
  let nowItem = null;
  const nextToday = [];
  const nextTomorrow = [];

  for (const it of items || []) {
    if (!it.enabled) continue;
    const startMin = parseTimeMin(it.time);
    if (startMin === null) continue;
    const defaultDur = (it.kind === "event" || it.kind === "band_reminder") ? 60 : 45;
    let endMin = it.end_time ? parseTimeMin(it.end_time.slice(-5)) : (startMin + defaultDur);
    if (endMin === null) endMin = startMin + defaultDur;
    if (endMin <= startMin) endMin += 1440;

    if (matchesDayOffset(it, 0)) {
      if (nowMin >= startMin && nowMin < endMin) {
        const total = Math.max(1, endMin - startMin);
        const remainMin = endMin - nowMin;
        const pct = Math.max(4, Math.min(100, Math.round(((nowMin - startMin) / total) * 100)));
        const info = { status: "now", remainMin, pct };
        byUid.set(it.uid, info);
        if (!nowItem) nowItem = { item: it, info };
      } else if (startMin > nowMin) {
        nextToday.push({ item: it, waitMin: startMin - nowMin });
      } else {
        byUid.set(it.uid, { status: "done" });
      }
    }
    if (matchesDayOffset(it, 1)) {
      nextTomorrow.push({ item: it, waitMin: (1440 - nowMin) + startMin });
    }
  }

  let nextItem = null;
  if (nextToday.length) {
    nextToday.sort((a, b) => a.waitMin - b.waitMin);
    const pick = nextToday[0];
    const info = { status: "next", waitMin: pick.waitMin, isTomorrow: false };
    byUid.set(pick.item.uid, info);
    nextItem = { item: pick.item, info };
  } else if (nextTomorrow.length) {
    nextTomorrow.sort((a, b) => a.waitMin - b.waitMin);
    const pick = nextTomorrow[0];
    const info = { status: "next", waitMin: pick.waitMin, isTomorrow: true };
    if (!byUid.has(pick.item.uid)) byUid.set(pick.item.uid, info);
    nextItem = { item: pick.item, info };
  }
  return { byUid, nowItem, nextItem };
}

export function renderAgenda() {
  const today = todayDateStr();
  const rows = state.scheduleItems.filter(it => matchesDayOffset(it)).map(it => ({
    time:it.time, title:it.title, kind:"日程",
  }));
  const scheduleCount = rows.length;
  const tasks = [...state.tasks.values()].filter(t => taskDay(t) === today);
  const pending = tasks.filter(t => t.status !== "completed");
  document.getElementById("plan-date").textContent = new Date().toLocaleDateString("zh-CN", {
    month: "long", day: "numeric", weekday: "long",
  });
  document.getElementById("plan-daily").textContent =
    `${scheduleCount} 项日程 · ${tasks.length && !pending.length ? "待办已完成" : pending.length + " 项待办"}`;
  for (const t of pending) {
    rows.push({time:t.scheduled_time?.slice(11,16) || t.deadline?.slice(11,16) || "全天",
      title:t.title, project:t.project_title, kind:t.scheduled_time || !t.deadline ? "待办" : "截止"});
  }
  const agenda = document.getElementById("today-agenda");
  agenda.replaceChildren();
  for (const r of rows.sort((a,b) => (a.time || "").localeCompare(b.time || ""))) {
    const row = document.createElement("div");
    row.innerHTML = `<time>${escapeHtml(r.time)}</time><span>${escapeHtml(r.title)}${r.project ? `<small>${escapeHtml(r.project)}</small>` : ""}</span><small>${r.kind}</small>`;
    agenda.append(row);
  }
  if (!rows.length) agenda.textContent = "今天还没有安排";
}

export function renderUnifiedSchedule() {
  renderAgenda();
  const s = state.scheduleSummary || {};
  const live = computeScheduleLiveStates(state.scheduleItems);
  const alarmEl = document.getElementById("sched-stat-alarm");
  const calEl = document.getElementById("sched-stat-cal");
  const nowEl = document.getElementById("sched-stat-now");
  const nextEl = document.getElementById("sched-stat-next");
  if (alarmEl) alarmEl.textContent = `🔔 硬件闹钟 ${s.alarm_count ?? 0}/${s.alarm_max ?? 10}`;
  if (calEl) calEl.textContent = `📅 手环日历 ${s.calendar_sync_count ?? 0}/${s.calendar_max ?? 50}`;
  if (nowEl) {
    if (live.nowItem) {
      const { item, info } = live.nowItem;
      nowEl.innerHTML = `<span class="dot ok" style="width:6px;height:6px;"></span> 当前：${escapeHtml(item.time)} ${escapeHtml(item.title)}（剩 ${fmtMinutesCountdown(info.remainMin)}）`;
      nowEl.classList.remove("hidden");
    } else {
      nowEl.classList.add("hidden");
    }
  }
  if (nextEl) {
    if (live.nextItem) {
      const { item, info } = live.nextItem;
      nextEl.textContent = info.isTomorrow
        ? `⏭ 下一个：明日 ${item.time} ${item.title}`
        : `⏭ 下一个：${item.time} ${item.title}（${fmtMinutesCountdown(info.waitMin)}后）`;
    } else {
      nextEl.textContent = "⏭ 今日已全部完成";
    }
  }
  const navPill = document.getElementById("nav-pill-sched");
  if (navPill && s.enabled_count != null) navPill.textContent = String(s.enabled_count);

  const listEl = document.getElementById("schedule-unified-list");
  if (!listEl) return;
  const f = state.scheduleFilter || "all";
  const filtered = state.scheduleItems.filter((it) => {
    if (f === "today") return matchesDayOffset(it, 0);
    if (f === "recurring") return it.kind === "recurring";
    if (f === "event") return it.kind === "event" || it.kind === "band_reminder";
    if (f === "alarm") return !!it.sync_alarm || it.kind === "band_alarm";
    return true;
  });

  listEl.innerHTML = filtered.map((it) => {
    const info = live.byUid.get(it.uid);
    const st = info ? info.status : "";
    const cardCls = st === "now"
      ? "sched-now"
      : (st === "next" ? "sched-next" : (st === "done" ? "sched-done" : (it.sync_alarm ? "accent-left" : "")));
    const timeColor = st === "now" ? "color:#34d399;" : (st === "next" ? "color:#fbbf24;" : "");
    const statusChip = st === "now"
      ? `<span class="chip ok"><span class="dot ok" style="width:6px;height:6px;"></span>进行中 · 剩 ${fmtMinutesCountdown(info.remainMin)}</span>`
      : (st === "next"
        ? `<span class="chip warn">⏭ 下一个 · ${info.isTomorrow ? "明日 " + escapeHtml(it.time) : fmtMinutesCountdown(info.waitMin) + "后"}</span>`
        : (st === "done" ? `<span class="chip" style="opacity:0.75;">今日已过</span>` : ""));

    const timeStr = it.kind === "event"
      ? `${(it.start_time || "").slice(5, 16)} ~ ${(it.end_time || "").slice(11, 16)}`
      : (it.end_time ? `${it.time}–${it.end_time}` : it.time);
    const typeChip = it.source === "band_native"
      ? `<span class="chip warn">手环原生</span>`
      : (it.kind === "event" ? `<span class="chip blue">单次日历</span>` : `<span class="chip">${escapeHtml(MODE_TEXT[it.mode] || it.mode)}</span>`);
    const chBadges = [
      it.sync_calendar ? `<span class="chip blue">📅 日历</span>` : "",
      it.sync_alarm ? `<span class="chip warn">🔔 硬件闹钟</span>` : "",
      it.push_notify ? `<span class="chip ok">📲 推送${it.vibrate ? "+震" : ""}</span>` : "",
    ].filter(Boolean).join("");
    return `
      <div class="row-card ${cardCls}" style="${it.enabled ? "" : "opacity:0.5;"}">
        <div class="row" style="gap: 12px; flex:1; min-width:0; align-items:flex-start;">
          <strong style="font-size:17px; min-width:96px; font-variant-numeric: tabular-nums; padding-top:2px; ${timeColor}">${escapeHtml(timeStr)}</strong>
          <div style="min-width:0; flex:1;">
            <div class="row" style="gap:6px; flex-wrap:wrap; align-items:center;">
              ${statusChip}
              <strong>${escapeHtml(it.title)}</strong>
              ${typeChip}
              ${chBadges}
            </div>
            ${it.message ? `<div class="card-sub" style="margin-top:4px;">${escapeHtml(it.message)}${it.location ? ` · 📍${escapeHtml(it.location)}` : ""}</div>` : ""}
          </div>
        </div>
        ${!it.enabled ? '<span class="chip">已关闭</span>' : ""}
        ${st === "now" ? `<div class="sched-now-bar"><i style="width:${info.pct}%;"></i></div>` : ""}
      </div>`;
  }).join("") || `<div class="empty-state">当前筛选下暂无日程</div>`;
}

export async function loadUnifiedSchedule(includeBand = false, onUpdated) {
  try {
    const d = await api(`/api/schedule?include_band=${includeBand ? "true" : "false"}`);
    state.scheduleItems = d.items || [];
    state.scheduleSummary = d.summary || {};
    state.alarms.clear();
    for (const a of (d.band_alarms || [])) state.alarms.set(a.id, a);
    state.reminders.clear();
    for (const r of (d.band_reminders || [])) state.reminders.set(r.id, r);
    renderUnifiedSchedule();
    renderAgentAlarmStatus(state.scheduleItems);
    onUpdated?.();
    if (d.band_warning && includeBand) showToast("读取手环部分警告: " + d.band_warning, "warn");
  } catch (e) {
    if (includeBand) showToast("加载日程失败: " + e.message, "err");
  }
}

export function openScheduleModal(uid = null) {
  const it = uid ? state.scheduleItems.find((x) => x.uid === uid) : null;
  state.editingSchedule = it || null;
  const kindSel = document.getElementById("sched-kind");
  kindSel.value = (it && (it.kind === "event" || it.kind === "band_reminder")) ? "event" : "recurring";
  kindSel.disabled = !!it;
  onSchedKindChange();

  document.getElementById("sched-modal-title").textContent = it ? `编辑日程：${it.title}` : "新建统一日程";
  document.getElementById("sched-title").value = it ? (it.title || "") : "";
  document.getElementById("sched-msg").value = it ? (it.message || "") : "";
  document.getElementById("sched-time").value = it ? (it.time || "09:00") : "09:00";
  document.getElementById("sched-end-time").value = it ? (it.end_time || "") : "";
  document.getElementById("sched-mode").value = it ? (it.mode || "everyday") : "everyday";
  const bits = it ? (it.week_days || 0) : 0;
  document.querySelectorAll("#sched-wd-pills input").forEach((cb) => {
    cb.checked = !!(bits & Number(cb.value));
    cb.parentElement.classList.toggle("checked", cb.checked);
  });
  toggleSchedWeekdayBox();

  document.getElementById("sched-ev-start").value = it && it.start_time ? toDatetimeLocalVal(it.start_time) : `${todayDateStr()}T16:00`;
  document.getElementById("sched-ev-end").value = it && it.event_end_time ? toDatetimeLocalVal(it.event_end_time) : `${todayDateStr()}T17:00`;
  document.getElementById("sched-loc").value = it ? (it.location || "") : "";
  document.getElementById("sched-allday").checked = it ? !!it.all_day : false;

  document.getElementById("sched-sync-cal").checked = it ? !!it.sync_calendar : true;
  document.getElementById("sched-sync-alarm").checked = it ? !!it.sync_alarm : false;
  document.getElementById("sched-push").checked = it ? !!it.push_notify : true;
  document.getElementById("sched-vib").checked = it ? !!it.vibrate : false;
  document.getElementById("sched-notify-min").value = it ? (it.notify_minutes_before ?? 5) : 5;
  document.getElementById("sched-enabled").checked = it ? !!it.enabled : true;

  const s = state.scheduleSummary || {};
  document.getElementById("sched-alarm-slot-hint").textContent = `硬件闹钟槽位：${s.alarm_count ?? 0}/${s.alarm_max ?? 10}`;
  openModal("modal-schedule");
}

export async function submitUnifiedSchedule(btn, hooks = {}) {
  const it = state.editingSchedule;
  const kind = it ? it.kind : document.getElementById("sched-kind").value;
  let wdBits = 0;
  if (document.getElementById("sched-mode").value === "custom") {
    document.querySelectorAll("#sched-wd-pills input:checked").forEach((cb) => { wdBits |= Number(cb.value); });
  }
  const body = {
    kind,
    title: document.getElementById("sched-title").value.trim() || "日程",
    message: document.getElementById("sched-msg").value.trim(),
    location: document.getElementById("sched-loc").value.trim(),
    time: document.getElementById("sched-time").value || "09:00",
    end_time: document.getElementById("sched-end-time").value || "",
    mode: document.getElementById("sched-mode").value,
    week_days: wdBits,
    start_time: document.getElementById("sched-ev-start").value,
    event_end_time: document.getElementById("sched-ev-end").value,
    date: (document.getElementById("sched-ev-start").value || "").slice(0, 10) || todayDateStr(),
    all_day: document.getElementById("sched-allday").checked,
    notify_minutes_before: Number(document.getElementById("sched-notify-min").value || 5),
    sync_calendar: document.getElementById("sched-sync-cal").checked,
    sync_alarm: document.getElementById("sched-sync-alarm").checked,
    push_notify: document.getElementById("sched-push").checked,
    vibrate: document.getElementById("sched-vib").checked,
    enabled: document.getElementById("sched-enabled").checked,
  };
  await withBtn(btn, "保存中...", async () => {
    try {
      const res = it
        ? await api(`/api/schedule/${encodeURIComponent(it.kind)}/${it.id}`, { method: "PUT", body: JSON.stringify(body) })
        : await api("/api/schedule", { method: "POST", body: JSON.stringify(body) });
      closeModal("modal-schedule");
      showToast(res.band_warning ? `已保存（手环暂未同步：${res.band_warning}）` : "日程已保存", res.band_warning ? "warn" : "ok");
      await loadUnifiedSchedule(false, hooks.onUpdated);
      hooks.refreshHealth?.();
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
    }
  });
}

export async function toggleUnifiedSchedule(uid, enabled, hooks = {}) {
  const it = state.scheduleItems.find((x) => x.uid === uid);
  if (!it) return;
  const body = { ...it, event_end_time: it.event_end_time || it.end_time || "", enabled: !!enabled };
  try {
    const res = await api(`/api/schedule/${encodeURIComponent(it.kind)}/${it.id}`, { method: "PUT", body: JSON.stringify(body) });
    showToast(enabled ? "已启用" : "已暂停", "ok");
    await loadUnifiedSchedule(false, hooks.onUpdated);
    if (res.band_warning) showToast("手环同步提示: " + res.band_warning, "warn");
  } catch (e) {
    showToast("更新失败: " + e.message, "err");
    loadUnifiedSchedule(false, hooks.onUpdated);
  }
}

export async function testUnifiedSchedule(id) {
  try {
    await api(`/api/routines/${id}/test`, { method: "POST" });
    showToast("已发送测试推送", "ok");
  } catch (e) {
    showToast("推送失败: " + e.message, "err");
  }
}

export async function deleteUnifiedSchedule(uid, hooks = {}) {
  const it = state.scheduleItems.find((x) => x.uid === uid);
  if (!it) return;
  try {
    await api(`/api/schedule/${encodeURIComponent(it.kind)}/${it.id}`, { method: "DELETE" });
    showToast("已删除日程", "ok");
    await loadUnifiedSchedule(false, hooks.onUpdated);
    hooks.refreshHealth?.();
  } catch (e) {
    showToast("删除失败: " + e.message, "err");
  }
}

export async function syncUnifiedSchedule(btn = null, onUpdated) {
  await withBtn(btn, "同步中...", async () => {
    try {
      const d = await api("/api/schedule/sync-band", { method: "POST" });
      await loadUnifiedSchedule(false, onUpdated);
      const warnTxt = (d.warnings && d.warnings.length) ? ` · ${d.warnings.length} 条警告` : "";
      showToast(`已同步：闹钟 ${d.alarms_synced} 条 · 手环日历 ${d.calendar_synced} 条${warnTxt}`, d.warnings && d.warnings.length ? "warn" : "ok");
    } catch (e) {
      showToast("同步手环失败: " + e.message, "err");
    }
  });
}

export function switchImportTab(tab) {
  document.querySelectorAll("#sched-import-seg .seg-btn").forEach((b) => {
    const active = b.dataset.itab === tab;
    b.classList.toggle("active", active);
    b.classList.toggle("amber", active);
  });
  document.getElementById("import-panel-text").classList.toggle("hidden", tab !== "text");
  document.getElementById("import-panel-ics").classList.toggle("hidden", tab !== "ics");
}

export function openScheduleImportModal(tab = "text") {
  switchImportTab(tab);
  openModal("modal-schedule-import");
}

export function applyTemplate(name) {
  document.getElementById("sched-batch-text").value = TEMPLATES[name] || "";
}

export async function submitUnifiedBatchImport(btn, hooks = {}) {
  await withBtn(btn, "导入中...", async () => {
    try {
      const d = await api("/api/schedule/batch", {
        method: "POST",
        body: JSON.stringify({
          content: document.getElementById("sched-batch-text").value,
          replace_existing: document.getElementById("sched-batch-replace").checked,
          sync_calendar: document.getElementById("sched-batch-cal").checked,
          sync_alarm: document.getElementById("sched-batch-alarm").checked,
          push_notify: true,
          vibrate: false,
        }),
      });
      closeModal("modal-schedule-import");
      showToast(`已导入 ${d.imported} 条日程`, "ok");
      await loadUnifiedSchedule(false, hooks.onUpdated);
      hooks.refreshHealth?.();
    } catch (e) {
      showToast("导入失败: " + e.message, "err");
    }
  });
}

export function readIcsFile(ev) {
  const f = ev.target.files && ev.target.files[0];
  if (!f) return;
  const r = new FileReader();
  r.onload = () => { document.getElementById("ics-content").value = String(r.result || ""); };
  r.readAsText(f);
}

export async function submitIcsImport(btn, hooks = {}) {
  const content = document.getElementById("ics-content").value.trim();
  if (!content) return showToast("请先选择或粘贴 .ics 内容", "err");
  await withBtn(btn, "导入中...", async () => {
    try {
      const d = await api("/api/calendar/import-ics", {
        method: "POST",
        body: JSON.stringify({ content, sync_to_band: document.getElementById("ics-sync-band").checked }),
      });
      closeModal("modal-schedule-import");
      document.getElementById("ics-content").value = "";
      showToast(`成功导入 ${d.imported} 条日历事件`, "ok");
      await loadUnifiedSchedule(false, hooks.onUpdated);
      hooks.refreshHealth?.();
    } catch (e) {
      showToast("导入失败: " + e.message, "err");
    }
  });
}

const AGENT_ALARM_PRESETS = {
  plan: {
    title: "Agent 每日计划",
    defaultTime: "09:00",
    mode: "everyday",
    message: "打开 Antigravity / Codex，让 Agent 查看近期数据并同步今日计划",
  },
  review: {
    title: "Agent 每日复盘",
    defaultTime: "22:00",
    mode: "everyday",
    message: "打开 Antigravity / Codex，让 Agent 复盘今天表现并锁定明日第一步",
  },
  goal_align: {
    title: "Agent 目标方向校准",
    defaultTime: "20:00",
    mode: "weekend",
    message: "和 Agent 回顾本周数据，校准长期方向与月度项目优先级",
  },
};

export function renderAgentAlarmStatus(items = state.scheduleItems || []) {
  for (const [key, preset] of Object.entries(AGENT_ALARM_PRESETS)) {
    const match = items.find((x) => (x.title || "").includes(preset.title) && x.enabled);
    const statusEl = document.getElementById(`agent-alarm-status-${key}`);
    const timeInp = document.getElementById(`agent-alarm-time-${key}`);
    if (statusEl) {
      if (match) {
        statusEl.textContent = `已开启 · ${match.time}${match.sync_alarm ? " (手环震动)" : ""}`;
        statusEl.className = "chip ok";
      } else {
        statusEl.textContent = "未设定";
        statusEl.className = "chip";
      }
    }
    if (timeInp && match && match.time) {
      timeInp.value = match.time;
    }
  }

  const wbAlarmEl = document.getElementById("wb-agent-alarms-summary");
  if (wbAlarmEl) {
    const planItem = items.find((x) => (x.title || "").includes("Agent 每日计划") && x.enabled);
    const revItem = items.find((x) => (x.title || "").includes("Agent 每日复盘") && x.enabled);
    const parts = [];
    if (planItem) parts.push(`计划 ${planItem.time}`);
    if (revItem) parts.push(`复盘 ${revItem.time}`);
    wbAlarmEl.textContent = parts.length ? parts.join(" · ") : "去设 Agent 闹钟";
  }
}

export async function setupAgentAlarm(kind, btn, hooks = {}) {
  const preset = AGENT_ALARM_PRESETS[kind];
  if (!preset) return;
  const timeInp = document.getElementById(`agent-alarm-time-${kind}`);
  const timeVal = (timeInp && timeInp.value) || preset.defaultTime;
  const existing = (state.scheduleItems || []).find((x) => (x.title || "").includes(preset.title));

  await withBtn(btn, "设置中...", async () => {
    try {
      const payload = {
        kind: "recurring",
        title: preset.title,
        time: timeVal,
        end_time: "",
        mode: preset.mode,
        week_days: 0,
        message: preset.message,
        sync_calendar: true,
        sync_alarm: true,
        push_notify: true,
        vibrate: true,
        notify_minutes_before: 0,
        enabled: true,
      };
      if (existing && existing.item_id != null) {
        await api(`/api/schedule/${encodeURIComponent(existing.kind || "recurring")}/${existing.item_id}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
      } else {
        await api("/api/schedule", {
          method: "POST",
          body: JSON.stringify(payload),
        });
      }
      showToast(`已设置「${preset.title}」闹钟 (${timeVal}) 并联动手环`, "ok");
      await loadUnifiedSchedule(false, hooks.onUpdated);
      renderAgentAlarmStatus();
      hooks.refreshHealth?.();
    } catch (e) {
      showToast("设置闹钟失败: " + e.message, "err");
    }
  });
}
