import { api, backdropClose, closeModal, openModal, showToast, withBtn } from "./api.js";
import { initSSE } from "./sse.js";
import { state } from "./store.js";
import {
  applyBatteryUI,
  applyScene,
  applyStatsUI,
  applyWeatherUI,
  autoLocateWeather,
  checkinFocus,
  disconnectBand,
  extendFocusNow,
  loadAgentBriefing,
  loadStudyFocus,
  loadWeather,
  markSceneButtons,
  pushAgentBriefing,
  pushMusicHud,
  refreshHealth,
  renderActiveFocusUI,
  renderHomeTimeline,
  runNlCommand,
  sendQuickNotify,
  setFocusPreset,
  startFocus,
  stopFocus,
  syncWeatherNow,
  toggleDnd,
  toggleOffWristNotif,
  toggleScreenOn,
  triggerVibrate,
  updateLiveDot,
} from "./views/home.js";
import {
  applyActivityCurrentUI,
  applyHealthOverviewUI,
  collectSnapshotNow,
  deleteStudyTask,
  labelCurrentPlace,
  loadActivitySummary,
  loadDailyTimeline,
  loadHealthMetrics,
  loadSnapshots,
  loadStudyTasks,
  loadUnifiedContext,
  openDevicesModal,
  openTaskModal,
  saveDeviceMeta,
  setChartMetric,
  setTimelineDeviceFilter,
  setTimelineViewMode,
  setTimelineZoom,
  submitStudyTask,
  syncHealthFilesNow,
  toggleTimelineIdle,
} from "./views/insights.js";
import {
  applyTemplate,
  computeScheduleLiveStates,
  deleteUnifiedSchedule,
  initWeekdayPills,
  loadUnifiedSchedule,
  onSchedKindChange,
  openScheduleImportModal,
  openScheduleModal,
  readIcsFile,
  renderUnifiedSchedule,
  setScheduleFilter,
  submitIcsImport,
  submitUnifiedBatchImport,
  submitUnifiedSchedule,
  switchImportTab,
  switchSchedSub,
  syncUnifiedSchedule,
  testUnifiedSchedule,
  toggleSchedWeekdayBox,
  toggleUnifiedSchedule,
} from "./views/schedule.js";
import {
  applyHealthConfigToForm,
  applySedentaryToForm,
  copyMcp,
  deleteBandRpk,
  installBandRpk,
  loadBandEvents,
  loadHealthConfig,
  loadLogs,
  loadMonitorConfig,
  loadMcp,
  loadRpks,
  loadSedentary,
  renderBandEvents,
  renderDayTimeline,
  saveDistractionRules,
  saveHealthConfig,
  saveMonitorConfig,
  saveSedentary,
  saveWeatherPrefs,
  syncRpkStateNow,
} from "./views/settings.js";

const renderHomeTimelineBound = () => renderHomeTimeline(computeScheduleLiveStates);

function switchTab(tabId) {
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${tabId}`));
  if (tabId === "insights") {
    loadUnifiedContext();
    loadDailyTimeline();
  } else if (tabId === "schedule") {
    loadUnifiedSchedule(false, renderHomeTimelineBound);
  }
}

function applySyncData(d) {
  if (!d) return;
  if (d.battery) applyBatteryUI(d.battery);
  if (d.info) {
    document.getElementById("chip-model").textContent = d.info.model || "M2401B1";
    document.getElementById("chip-fw").textContent = "FW " + (d.info.firmware || "--");
  }
  if (d.stats) applyStatsUI(d.stats);
  if (d.screen_on_notifications) document.getElementById("screen-on-toggle").checked = !!d.screen_on_notifications.enabled;
  if (d.misc_notification_settings) document.getElementById("allow-offwrist-toggle").checked = !d.misc_notification_settings.only_when_worn;
  if (d.dnd) document.getElementById("dnd-toggle").checked = !!d.dnd.enabled;
  if (d.alarms) {
    state.alarms.clear();
    for (const a of (d.alarms.alarms || [])) state.alarms.set(a.id, a);
    loadUnifiedSchedule(false, renderHomeTimelineBound);
  }
  if (d.reminders) {
    state.reminders.clear();
    for (const r of (d.reminders.reminders || [])) state.reminders.set(r.id, r);
    loadUnifiedSchedule(false, renderHomeTimelineBound);
  }
  if (d.sedentary) applySedentaryToForm(d.sedentary);
  if (d.health_config) applyHealthConfigToForm(d.health_config);
  const chip = document.getElementById("sync-elapsed-chip");
  if (chip && d.elapsed_ms != null) {
    chip.textContent = `${d.elapsed_ms}ms`;
    chip.classList.remove("hidden");
  }
}

async function loadCachedState() {
  try {
    const d = await api("/api/band/cached-state");
    if (d.cached && d.state) applySyncData(d.state);
  } catch (_) {}
}

async function syncAllBand(silent = false) {
  const btn = document.getElementById("btn-sync-all");
  await withBtn(btn, silent ? null : "同步中...", async () => {
    try {
      const d = await api("/api/band/sync-all?wait=18.0");
      applySyncData(d);
      loadSnapshots();
      loadHealthMetrics();
      loadAgentBriefing();
      refreshHealth();
      if (!silent) showToast(`同步完成 (${d.elapsed_ms ?? "--"}ms)`, "ok");
    } catch (e) {
      if (!silent) showToast("同步失败: " + e.message, "err");
    }
  });
}

function refreshAllLight() {
  refreshHealth();
  loadStudyFocus();
  loadStudyTasks(renderHomeTimelineBound);
  loadActivitySummary();
  loadAgentBriefing();
  loadUnifiedSchedule(false, renderHomeTimelineBound);
}

function startTaskFocus(id, btn) {
  const t = state.tasks.get(id);
  if (t) {
    startFocus(btn, t.id, t.title, t.planned_minutes, t.strictness, {
      loadStudyTasks: () => loadStudyTasks(renderHomeTimelineBound),
      switchTab,
    });
  }
}

async function completeStudyTask(id) {
  const t = state.tasks.get(id);
  if (!t) return;
  try {
    await api(`/api/study/tasks/${id}`, { method: "PUT", body: JSON.stringify({ ...t, status: "completed" }) });
    showToast(`已完成「${t.title}」`, "ok");
    loadStudyTasks(renderHomeTimelineBound);
    refreshHealth();
  } catch (e) {
    showToast("失败: " + e.message, "err");
  }
}

// Expose handlers required by inline HTML attributes and dynamic templates
window.__evokeState = state;
Object.assign(window, {
  switchTab,
  switchSchedSub,
  openModal,
  closeModal,
  backdropClose,
  runNlCommand: () => runNlCommand({ refreshAllLight }),
  applyScene: (scene, btn) => applyScene(scene, btn, {
    refreshAllLight,
    loadMonitorConfig: () => loadMonitorConfig(markSceneButtons),
    syncAllBand,
  }),
  refreshHealth,
  syncWeatherNow: (btn) => syncWeatherNow(btn, loadLogs),
  autoLocateWeather: (btn) => autoLocateWeather(btn, loadLogs),
  loadRpks,
  installBandRpk,
  deleteBandRpk,
  syncRpkStateNow,
  syncAllBand,
  triggerVibrate,
  disconnectBand,
  toggleDnd,
  toggleScreenOn,
  toggleOffWristNotif,
  sendQuickNotify,
  pushMusicHud: (btn) => pushMusicHud(btn, loadLogs),
  loadAgentBriefing,
  pushAgentBriefing: (btn) => pushAgentBriefing(btn, loadLogs),
  loadBandEvents,
  renderBandEvents,
  openDevicesModal,
  saveDeviceMeta,
  setTimelineDeviceFilter,
  setTimelineViewMode,
  setTimelineZoom,
  toggleTimelineIdle,
  loadDailyTimeline,
  labelCurrentPlace,
  setFocusPreset,
  startFocus: (btn) => startFocus(btn, null, null, null, null, {
    loadStudyTasks: () => loadStudyTasks(renderHomeTimelineBound),
    switchTab,
  }),
  checkinFocus,
  extendFocusNow,
  stopFocus: (status, markDone, btn) => stopFocus(status, markDone, btn, {
    loadStudyTasks: () => loadStudyTasks(renderHomeTimelineBound),
  }),
  startTaskFocus,
  completeStudyTask,
  openTaskModal,
  submitStudyTask: (btn) => submitStudyTask(btn, {
    loadStudyTasks: () => loadStudyTasks(renderHomeTimelineBound),
    refreshHealth,
  }),
  deleteStudyTask: (id) => deleteStudyTask(id, {
    loadStudyTasks: () => loadStudyTasks(renderHomeTimelineBound),
    refreshHealth,
  }),
  saveMonitorConfig,
  saveDistractionRules: (btn) => saveDistractionRules(btn, loadActivitySummary),
  saveWeatherPrefs: (btn) => saveWeatherPrefs(btn, applyWeatherUI),
  setChartMetric,
  collectSnapshotNow: (btn) => collectSnapshotNow(btn, { applyBatteryUI, applyStatsUI }),
  syncHealthFilesNow: (btn) => syncHealthFilesNow(btn, loadLogs),
  loadHealthConfig,
  saveHealthConfig,
  toggleSchedWeekdayBox,
  onSchedKindChange,
  setScheduleFilter,
  openScheduleModal,
  submitUnifiedSchedule: (btn) => submitUnifiedSchedule(btn, { onUpdated: renderHomeTimelineBound, refreshHealth }),
  toggleUnifiedSchedule: (uid, enabled) => toggleUnifiedSchedule(uid, enabled, { onUpdated: renderHomeTimelineBound }),
  testUnifiedSchedule,
  deleteUnifiedSchedule: (uid) => deleteUnifiedSchedule(uid, { onUpdated: renderHomeTimelineBound, refreshHealth }),
  syncUnifiedSchedule: (btn) => syncUnifiedSchedule(btn, renderHomeTimelineBound),
  switchImportTab,
  openScheduleImportModal,
  applyTemplate,
  submitUnifiedBatchImport: (btn) => submitUnifiedBatchImport(btn, { onUpdated: renderHomeTimelineBound, refreshHealth }),
  readIcsFile,
  submitIcsImport: (btn) => submitIcsImport(btn, { onUpdated: renderHomeTimelineBound, refreshHealth }),
  renderDayTimeline,
  loadSedentary,
  saveSedentary,
  loadLogs,
  copyMcp,
});

// Event bindings & boot
document.querySelectorAll(".nav-item").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    const inp = document.getElementById("cmd-input");
    inp.focus();
    inp.select();
  }
});

initWeekdayPills();
renderDayTimeline();
loadCachedState();
loadWeather();
refreshHealth();
loadMonitorConfig(markSceneButtons);
loadSnapshots();
loadHealthMetrics();
loadStudyTasks(renderHomeTimelineBound);
loadStudyFocus();
loadActivitySummary();
loadUnifiedContext();
loadDailyTimeline();
loadAgentBriefing();
loadBandEvents();
loadUnifiedSchedule(false, renderHomeTimelineBound);
loadLogs();
loadMcp();
loadRpks();
initSSE({
  updateLiveDot,
  applyActivityCurrentUI,
  renderBandEvents,
  refreshHealth,
  loadBandEvents,
  loadStudyFocus,
  loadAgentBriefing,
  loadActivitySummary,
  loadUnifiedContext,
  applyWeatherUI,
  markSceneButtons,
  loadMonitorConfig: () => loadMonitorConfig(markSceneButtons),
  loadLogs,
  loadSnapshots,
  loadHealthMetrics,
  applyHealthOverviewUI,
  loadRpks,
});
syncAllBand(true);

setInterval(() => {
  if (state.activeFocus) {
    if (state.activeFocus.remaining_seconds > 0) state.activeFocus.remaining_seconds -= 1;
    if (state.activeFocus.next_checkin_in_seconds > 0) state.activeFocus.next_checkin_in_seconds -= 1;
    renderActiveFocusUI();
  }
}, 1000);

setInterval(refreshHealth, 30000);
setInterval(() => {
  if (state.scheduleItems.length) {
    renderUnifiedSchedule();
    renderHomeTimelineBound();
  }
}, 30000);
setInterval(() => {
  loadStudyFocus();
  loadActivitySummary();
  loadUnifiedContext();
  loadAgentBriefing();
}, 20000);
