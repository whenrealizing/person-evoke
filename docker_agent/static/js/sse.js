import { showToast } from "./api.js";
import { state } from "./store.js";

let _lastCtxSyncMs = 0;

export function initSSE(handlers) {
  if (state.sse) state.sse.close();
  const es = new EventSource("/api/events");
  state.sse = es;
  es.onopen = () => {
    state.sseOpen = true;
    handlers.updateLiveDot?.();
  };
  es.onerror = () => {
    state.sseOpen = false;
    handlers.updateLiveDot?.();
  };

  const handleEvent = (type, msg) => {
    try {
      const p = JSON.parse(msg.data || "{}");
      const d = p.data && typeof p.data === "object" ? p.data : p;
      if (type === "connected") {
        state.sseOpen = true;
        handlers.updateLiveDot?.();
        if (d.current_mac_app) handlers.applyActivityCurrentUI?.(d.current_mac_app);
        if (Array.isArray(d.recent_band_events)) {
          state.bandEvents = d.recent_band_events;
          handlers.renderBandEvents?.(state.bandEvents);
        }
      } else if (type === "band_connection") {
        handlers.refreshHealth?.();
      } else if (type === "band_event") {
        handlers.loadBandEvents?.();
        if (d.key) showToast(`手环按键: ${d.key}`, "ok");
      } else if (type === "band_find_phone") {
        showToast("手环触发了反向寻手机，Mac 已发出提醒！", "ok");
        handlers.loadBandEvents?.();
      } else if (type === "focus_update") {
        handlers.loadStudyFocus?.();
        handlers.loadAgentBriefing?.();
      } else if (type === "activity_update") {
        handlers.applyActivityCurrentUI?.(d, d.distraction_streak_sec);
        handlers.loadActivitySummary?.();
        if (Date.now() - _lastCtxSyncMs > 15000) {
          _lastCtxSyncMs = Date.now();
          handlers.loadUnifiedContext?.();
          handlers.loadWorkbench?.();
        }
      } else if (type === "weather_update") {
        handlers.applyWeatherUI?.(d);
      } else if (type === "scene_update") {
        if (d.scene) handlers.markSceneButtons?.(d.scene);
        if (typeof d.dnd_enabled === "boolean") {
          document.getElementById("dnd-toggle").checked = d.dnd_enabled;
        }
        handlers.loadMonitorConfig?.();
        handlers.loadAgentBriefing?.();
      } else if (type === "alert_fired") {
        showToast(`监督报警: ${d.title || "手环提醒"}`, "err");
        handlers.loadLogs?.();
      } else if (type === "snapshot_saved") {
        handlers.loadSnapshots?.();
        handlers.loadHealthMetrics?.();
      } else if (type === "health_synced") {
        if (d.overview) handlers.applyHealthOverviewUI?.(d.overview);
        else handlers.loadHealthMetrics?.();
      } else if (type === "rpk_progress") {
        const wrap = document.getElementById("rpk-progress-wrap");
        wrap.classList.remove("hidden");
        document.getElementById("rpk-progress-bar").style.width = `${d.percent ?? 0}%`;
        document.getElementById("rpk-progress-pct").textContent = `${d.percent ?? 0}%`;
        document.getElementById("rpk-progress-text").textContent = `上传分片 ${d.part ?? 0}/${d.total ?? 0}...`;
      } else if (type === "rpk_installed") {
        handlers.loadRpks?.();
      } else if (type === "workbench_update") {
        handlers.refreshAgentData?.();
        handlers.loadWorkbench?.();
      } else if (type === "review_updated") {
        handlers.refreshCoach?.();
        handlers.refreshAgentData?.();
        handlers.loadWorkbench?.();
        handlers.loadReviewBundle?.();
      } else if (type === "micro_nudge") {
        showToast("已坐在电脑前一段时间，先做 8 分钟起步试试", "ok");
        handlers.loadWorkbench?.();
      } else if (type === "micro_completed") {
        showToast(`8 分钟起步已完成：「${d.title || "核心任务"}」，可顺势继续 1 小时`, "ok");
        handlers.loadWorkbench?.();
      } else if (type === "distraction_prompt") {
        showToast(`当前为什么停下来？(${d.app_or_domain || "分心提醒"})`, "err");
        handlers.loadWorkbench?.();
      } else if (type === "stuck_help") {
        showToast("已记录卡点，可在今日工作台做 2 步拆解", "ok");
        handlers.openStuckHelpModal?.(d);
      } else if (type === "bedtime_review") {
        showToast(`距离目标入睡 ${d.bedtime_target || "23:30"} 还有 1 小时，可开始 3 分钟复盘`, "ok");
        handlers.loadWorkbench?.();
      }
    } catch (_) {}
  };

  [
    "connected",
    "band_connection",
    "band_event",
    "band_find_phone",
    "focus_update",
    "activity_update",
    "weather_update",
    "scene_update",
    "alert_fired",
    "snapshot_saved",
    "health_synced",
    "rpk_progress",
    "rpk_installed",
    "workbench_update",
    "review_updated",
    "micro_nudge",
    "micro_completed",
    "distraction_prompt",
    "stuck_help",
    "bedtime_review",
  ].forEach((name) => es.addEventListener(name, (msg) => handleEvent(name, msg)));
}
