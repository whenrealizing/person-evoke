import { reveal } from "./motion.js";
import { loadOverview } from "./views/overview.js";
import { renderScreenActivity } from "./views/day.js";
import { refreshTodayTimeline } from "./views/insights.js";
import { api, backdropClose, closeModal, openModal, showToast, withBtn } from "./api.js";
import { parseLocation, syncBrowserUrl } from "./router.js";
import { initSSE } from "./sse.js";
import { state } from "./store.js";
import {
  acceptRecoveryPlan,
  applyBatteryUI,
  applyScene,
  applyStatsUI,
  applyWeatherUI,
  autoLocateWeather,
  checkinFocus,
  continueOneHourFocus,
  disconnectBand,
  extendFocusNow,
  loadAgentBriefing,
  loadStudyFocus,
  loadWeather,
  loadWorkbench,
  markSceneButtons,
  openStuckHelpModal,
  pushAgentBriefing,
  pushMusicHud,
  refreshHealth,
  renderActiveFocusUI,
  renderHomeTimeline,
  runNlCommand,
  sendQuickNotify,
  setFocusPreset,
  startFocus,
  startMicroEightMin,
  startStuckMicroStep,
  stopFocus,
  submitDistractionChoice,
  syncWeatherNow,
  toggleDnd,
  toggleOffWristNotif,
  toggleScreenOn,
  toggleWorkbenchMode,
  triggerVibrate,
  updateLiveDot,
} from "./views/home.js";
import {
  addRuleTag,
  applyActivityCurrentUI,
  applyHealthOverviewUI,
  collectSnapshotNow,
  deleteStudyTask,
  deleteWorkoutItem,
  labelCurrentPlace,
  loadActivitySummary,
  loadDailyTimeline,
  loadHealthMetrics,
  loadInsightsComparison,
  loadSnapshots,
  loadStudyTasks,
  loadUnifiedContext,
  loadWorkouts,
  openDevicesModal,
  openTaskModal,
  removeRuleTag,
  renderAllRuleTagEditors,
  saveDeviceMeta,
  setChartMetric,
  setTimelineDeviceFilter,
  setTimelineViewMode,
  setTimelineZoom,
  submitStudyTask,
  switchInsightsSubTab,
  syncHealthFilesNow,
  toggleTimelineIdle,
} from "./views/insights.js";
import {
  deleteGoalItem,
  loadGoals,
  openGoalModal,
  openProjectLogModal,
  openWizardModal,
  setGoalsFilter,
  submitGoalForm,
  submitOneDayWizard,
  submitProjectLog,
  submitReleaseFeedback,
} from "./views/goals.js";
import {
  convertNoteToProject,
  copyAgentSkillPrompt,
  copyAiReviewPrompt,
  deleteNoteItem,
  loadNotes,
  loadReviewBundle,
  loadReviewsHistory,
  openNoteModal,
  saveManualReview,
  selectReviewDate,
  submitNoteForm,
} from "./views/reviews.js";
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
  renderAgentAlarmStatus,
  renderUnifiedSchedule,
  setScheduleFilter,
  setupAgentAlarm,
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
  syncRpkStateNow,
} from "./views/settings.js";

const renderHomeTimelineBound = () => renderHomeTimeline(computeScheduleLiveStates);

function switchTab(tabId, sub = null, { updateUrl = true, replace = false } = {}) {
  const planning = tabId === "goals" || tabId === "schedule";
  document.getElementById("plan-head").classList.toggle("hidden", !planning);
  if (document.getElementById(`tab-${tabId}`)?.classList.contains("hidden")) window.scrollTo(0, 0);
  document.querySelectorAll(".nav-item, .plan-switch a").forEach((b) => {
    const active = b.dataset.tab === tabId || (planning && b.matches(".nav-item[data-tab=schedule]"));
    b.classList.toggle("active", active);
    if (active) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${tabId}`));

  reveal(document.getElementById(`tab-${tabId}`));
  if (tabId === "insights") {
    const targetSub = sub || "overview";
    switchInsightsSubTab(targetSub, { updateUrl: false });
    if (updateUrl) syncBrowserUrl("insights", targetSub, { replace });
    return;
  }

  if (updateUrl) syncBrowserUrl(tabId, sub, { replace });

  if (tabId === "home") {
    loadWorkbench();
    if (state.timelineData) refreshTodayTimeline();
    loadWorkouts();
  } else if (tabId === "settings") {
    loadHealthConfig();
    loadSedentary();
    loadMonitorConfig();
  } else if (tabId === "goals") {
    loadGoals();
    renderAgentAlarmStatus();
  } else if (tabId === "schedule") {
    loadUnifiedSchedule(false, renderHomeTimelineBound);
    loadStudyTasks(renderHomeTimelineBound);
    loadGoals();
  } else if (tabId === "reviews") {
    loadReviewBundle();
    loadReviewsHistory();
    loadNotes();
  }
}

function applyRouteFromLocation({ replace = false } = {}) {
  const { tab, sub, params } = parseLocation(window.location);
  if (tab === "reviews" && params.get("date")) {
    const inp = document.getElementById("rev-date-input");
    if (inp) inp.value = params.get("date");
  }
  switchTab(tab, sub, { updateUrl: true, replace });
}

function applySyncData(d) {
  if (!d) return;
  if (d.battery) applyBatteryUI(d.battery);
  if (d.info) {
    document.getElementById("chip-model").textContent = d.info.model || "M2401B1";
    document.getElementById("chip-fw").textContent = "FW " + (d.info.firmware || "--");
  }
  if (d.stats) applyStatsUI(d.stats);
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
    const ms = Number(d.elapsed_ms);
    chip.textContent = ms >= 1000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.round(ms)}ms`;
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
      loadWorkbench();
      refreshHealth();
      if (!silent) showToast(`同步完成 (${d.elapsed_ms ?? "--"}ms)`, "ok");
    } catch (e) {
      if (!silent) showToast("同步失败: " + e.message, "err");
    }
  });
}

function refreshAllLight() {
  refreshHealth();
  loadWorkbench();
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
    loadWorkbench();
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
  switchInsightsSubTab,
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
  loadWorkbench,
  startMicroEightMin,
  continueOneHourFocus,
  acceptRecoveryPlan,
  toggleWorkbenchMode,
  submitDistractionChoice,
  openStuckHelpModal,
  startStuckMicroStep,
  setGoalsFilter,
  loadGoals,
  openWizardModal,
  submitOneDayWizard: (btn) => submitOneDayWizard(btn, { onUpdated: refreshAllLight }),
  openGoalModal,
  submitGoalForm: (btn) => submitGoalForm(btn, { onUpdated: refreshAllLight }),
  deleteGoalItem: (id) => deleteGoalItem(id, { onUpdated: refreshAllLight }),
  openProjectLogModal,
  submitProjectLog: (btn) => submitProjectLog(btn, { onUpdated: loadWorkbench }),
  submitReleaseFeedback,
  loadReviewBundle,
  selectReviewDate,
  saveManualReview: (btn) => saveManualReview(btn, { onUpdated: loadWorkbench }),
  copyAiReviewPrompt,
  copyAgentSkillPrompt,
  openNoteModal,
  submitNoteForm,
  convertNoteToProject: (id, btn) => convertNoteToProject(id, btn, { onConverted: loadGoals }),
  deleteNoteItem,
  loadWorkouts,
  deleteWorkoutItem,
  loadInsightsComparison,
  addRuleTag,
  removeRuleTag,
  renderAllRuleTagEditors,
  setupAgentAlarm: (kind, btn) => setupAgentAlarm(kind, btn, { onUpdated: renderHomeTimelineBound, refreshHealth }),
  openDevicesModal,
  saveDeviceMeta,
  setTimelineDeviceFilter,
  setTimelineViewMode,
  setTimelineZoom,
  toggleTimelineIdle,
  loadDailyTimeline,
  labelCurrentPlace,
  setFocusPreset,
  startFocus: (btn) => startFocus(btn, state.workbench?.workbench_state === "ready" ? state.workbench.top_tasks?.[0]?.id : null, null, null, null, {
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
  setChartMetric,
  collectSnapshotNow: (btn) => collectSnapshotNow(btn, { applyBatteryUI, applyStatsUI }),
  syncHealthFilesNow: (btn) => syncHealthFilesNow(btn, loadLogs),
  loadHealthConfig,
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
  loadSedentary,
  loadLogs,
  copyMcp,
});

// Event bindings & boot
document.getElementById("day-jump").addEventListener("click", () => {
  document.getElementById("home-hero-stage").scrollIntoView({block:"start"});
});
document.querySelectorAll(".nav-item, .plan-switch a").forEach((el) => {
  el.addEventListener("click", (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
    e.preventDefault();
    switchTab(el.dataset.tab);
  });
});
window.addEventListener("popstate", () => applyRouteFromLocation({ replace: true }));
state.chartMetric = "heart_rate_bpm";
initWeekdayPills();
applyRouteFromLocation({ replace: true });
loadCachedState();
loadWeather();
refreshHealth();
loadMonitorConfig(markSceneButtons);
loadSnapshots();
loadHealthMetrics();
loadWorkouts();
loadGoals();
loadWorkbench();
loadStudyTasks(renderHomeTimelineBound);
loadStudyFocus();
loadActivitySummary();
loadUnifiedContext();
loadDailyTimeline();
loadAgentBriefing();
loadBandEvents();
loadUnifiedSchedule(false, renderHomeTimelineBound);
loadReviewBundle();
loadReviewsHistory();
loadNotes();
loadLogs();
loadMcp();
loadRpks();
// Updates may come from an external Agent while any view is open.
let refreshTimer;
function refreshAgentData() {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => {
    loadGoals();
    loadStudyTasks(renderHomeTimelineBound);
    loadUnifiedSchedule(false, renderHomeTimelineBound);
    loadReviewsHistory();
    loadNotes();
    loadWorkouts();
  }, 300);
}

initSSE({
  refreshAgentData,
  refreshCoach: () => {
    if (!document.getElementById("tab-insights").classList.contains("hidden") && state.insightsSubTab==="overview") loadOverview();
  },
  updateLiveDot,
  applyActivityCurrentUI,
  renderBandEvents,
  refreshHealth,
  loadBandEvents,
  loadStudyFocus,
  loadWorkbench,
  loadReviewBundle,
  openStuckHelpModal,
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

let planMinute = Math.floor(Date.now() / 60000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    loadWorkbench();
    loadStudyTasks(renderHomeTimelineBound);
  }
});
setInterval(() => {
  const minute = Math.floor(Date.now() / 60000);
  if (minute !== planMinute && !document.hidden && state.workbench) {
    planMinute = minute;
    renderScreenActivity(state.workbench);
  }
  if (state.activeFocus) {
    if (state.activeFocus.remaining_seconds > 0) state.activeFocus.remaining_seconds -= 1;
    if (state.activeFocus.next_checkin_in_seconds > 0) state.activeFocus.next_checkin_in_seconds -= 1;
    renderActiveFocusUI();
  }
}, 1000);

setInterval(refreshHealth, 30000);
setInterval(() => {
  if (document.hidden || document.getElementById("tab-home").classList.contains("hidden")) return;
  loadWorkouts();
  loadHealthMetrics();
  const input = document.getElementById("ctx-timeline-date");
  if (input.value === state.workbench?.date) loadDailyTimeline();
  else refreshTodayTimeline();
}, 120000);
setInterval(() => {
  if (!document.hidden) loadUnifiedSchedule(false, renderHomeTimelineBound);
}, 30000);
setInterval(() => {
  loadStudyFocus();
  loadWorkbench();
  loadActivitySummary();
  loadUnifiedContext();
  loadAgentBriefing();
}, 20000);

// Pointer-tracking warm specular glass highlight
let _sheenRaf = 0;
document.addEventListener("pointermove", (e) => {
  if (_sheenRaf) return;
  const target = e.target?.closest?.(".card, .hero-stage, .kpi-tile");
  if (!target) return;
  const cx = e.clientX;
  const cy = e.clientY;
  _sheenRaf = requestAnimationFrame(() => {
    _sheenRaf = 0;
    const rect = target.getBoundingClientRect();
    target.style.setProperty("--mx", `${cx - rect.left}px`);
    target.style.setProperty("--my", `${cy - rect.top}px`);
  });
}, { passive: true });
