import { api, closeModal, escapeHtml, showToast, toMins, withBtn } from "../api.js";
import { EV_LABELS, state } from "../store.js";

export async function loadRpks(btn = null) {
  await withBtn(btn, "读取中...", async () => {
    try {
      const d = await api("/api/band/rpks");
      const loc = d.local_rpk;
      document.getElementById("rpk-local-info").textContent = loc
        ? `已编译本地包：${loc.name} (${loc.id} · v${loc.version_name} · ${(loc.size / 1024).toFixed(1)} KB)`
        : "未检测到本地 .rpk 包，请在 band_rpk/ 运行 build_rpk.sh";
      state.rpkApps = d.apps || [];
      document.getElementById("rpk-apps-list").innerHTML = state.rpkApps.map((a, idx) => `
        <div class="feed-item">
          <div class="feed-left">
            <span class="chip ${a.id === "com.personevoke.band" ? "ok" : "blue"}">${a.id === "com.personevoke.band" ? "Person Evoke" : "已安装"}</span>
            <strong>${escapeHtml(a.name)}</strong>
            <span class="feed-detail">${escapeHtml(a.id)}</span>
          </div>
          <button class="btn btn-danger btn-sm" onclick="deleteBandRpk(${idx}, this)">卸载</button>
        </div>`).join("") || `<div class="empty-state" style="padding:12px;">${d.band_error ? "手环读取失败: " + escapeHtml(d.band_error) : "手环暂未安装第三方 .rpk 小程序"}</div>`;
      if (btn) showToast(`已读取 ${state.rpkApps.length} 个手环小程序`, "ok");
    } catch (e) {
      if (btn) showToast("读取失败: " + e.message, "err");
    }
  });
}

export async function installBandRpk(btn) {
  const wrap = document.getElementById("rpk-progress-wrap");
  const bar = document.getElementById("rpk-progress-bar");
  const pct = document.getElementById("rpk-progress-pct");
  const txt = document.getElementById("rpk-progress-text");
  wrap.classList.remove("hidden");
  bar.style.width = "5%";
  pct.textContent = "5%";
  txt.textContent = "正在请求手环接收 .rpk...";
  await withBtn(btn, "安装推送中...", async () => {
    try {
      const d = await api("/api/band/rpk/install", { method: "POST", body: JSON.stringify({}) });
      bar.style.width = "100%";
      pct.textContent = "100%";
      txt.textContent = "手环安装完成！";
      showToast(`小程序 ${d.meta?.id || ""} 安装成功（${d.total_parts} 片）`, "ok");
      loadRpks();
      loadLogs();
    } catch (e) {
      txt.textContent = "安装失败: " + e.message;
      showToast("安装失败: " + e.message, "err");
    }
  });
}

export async function deleteBandRpk(idx, btn) {
  const app = state.rpkApps[idx];
  if (!app) return;
  await withBtn(btn, "卸载中...", async () => {
    try {
      await api(`/api/band/rpk/${encodeURIComponent(app.id)}`, { method: "DELETE" });
      showToast(`已卸载 ${app.name}`, "ok");
      loadRpks();
      loadLogs();
    } catch (e) {
      showToast("卸载失败: " + e.message, "err");
    }
  });
}

export async function syncRpkStateNow(btn) {
  await withBtn(btn, "推送中...", async () => {
    try {
      const d = await api("/api/band/rpk/send", { method: "POST", body: JSON.stringify({ sync_state: true }) });
      showToast(`已同步状态到手环小程序 (${d.bytes_sent}B)`, "ok");
      loadLogs();
    } catch (e) {
      showToast("推送失败: " + e.message, "err");
    }
  });
}

export async function loadMonitorConfig(markSceneButtons) {
  try {
    const d = await api("/api/monitor/config");
    const c = d.config;
    document.getElementById("device-rhythm").textContent =
      `核心专注 ${c.core_focus_target_min ?? 60} 分钟 · 目标入睡 ${c.bedtime_target || "—"} · 监测时段 ${c.active_hours_start} – ${c.active_hours_end}`;
    document.getElementById("cfg-mac-en").checked = c.mac_monitor_enabled !== false;
    document.getElementById("cfg-hud-en").checked = c.music_hud_enabled !== false;
    document.getElementById("cfg-grace-sec").value = c.distraction_grace_sec ?? 30;
    document.getElementById("cfg-whitelist").value = c.focus_whitelist || "";
    document.getElementById("cfg-blacklist").value = c.distraction_blacklist || "";
    document.getElementById("cfg-url-whitelist").value = c.focus_url_whitelist || "";
    document.getElementById("cfg-url-blacklist").value = c.distraction_url_blacklist || "";

    const wCityEl = document.getElementById("w-city");
    if (wCityEl) wCityEl.textContent = c.weather_city || "Beijing";
    if (c.active_scene) markSceneButtons?.(c.active_scene);
    window.renderAllRuleTagEditors?.();
  } catch (_) {}
}

export function applyHealthConfigToForm(cfg) {
  if (!cfg) return;
  const status = value => value == null ? "未知" : value ? "开启" : "关闭";
  document.getElementById("device-health").textContent =
    `心率 ${status(cfg.heart_rate?.enabled)} · 血氧 ${status(cfg.spo2?.mode)} · 压力 ${status(cfg.stress?.all_day_tracking)}`;
}

export async function loadHealthConfig(btn = null) {
  await withBtn(btn, "读取中...", async () => {
    try {
      const d = await api("/api/band/health/config");
      applyHealthConfigToForm(d.config);
      if (btn) showToast("已读取手环体征监测配置", "ok");
    } catch (e) {
      if (btn) showToast("读取体征配置失败: " + e.message, "err");
    }
  });
}

export function applySedentaryToForm(s) {
  if (!s) return;
  document.getElementById("device-sedentary").textContent =
    s.on ? `久坐提醒 ${s.start_time} – ${s.end_time}` : "久坐提醒已关闭";
}

export async function loadSedentary(btn = null) {
  await withBtn(btn, "读取中...", async () => {
    try {
      const d = await api("/api/band/sedentary");
      applySedentaryToForm(d.sedentary);
      if (btn) showToast("已同步久坐设置", "ok");
    } catch (e) {
      if (btn) showToast("读取失败: " + e.message, "err");
    }
  });
}

export function renderBandEvents(events) {
  const el = document.getElementById("band-events-feed");
  const showHb = document.getElementById("show-heartbeat-ev")?.checked;
  const list = (events || []).filter((ev) => showHb || ev.type !== "device_state");
  el.innerHTML = list.slice(0, 20).map((ev) => {
    const label = EV_LABELS[ev.type] || ev.type;
    let detail = "";
    if (ev.key) detail = `按键: ${ev.key}`;
    else if (ev.type === "find_phone") detail = ev.active ? "已响铃提醒 Mac" : "停止响铃";
    else if (ev.type === "weather_request") detail = "手环请求最新天气";
    else if (ev.type === "notif_open_on_phone") detail = `确认通知 #${ev.id ?? ""}`;
    else if (ev.type === "notif_dismiss") detail = "划掉手环通知";
    else detail = ev.type;
    return `
      <div class="feed-item">
        <div class="feed-left"><span class="dot ok"></span><span class="chip blue">${escapeHtml(label)}</span><span class="feed-detail">${escapeHtml(detail)}</span></div>
        <span class="feed-time">${escapeHtml((ev.at || "").slice(11, 19))}</span>
      </div>`;
  }).join("") || `<div class="empty-state" style="padding:14px;">等待手环按键或寻手机事件...</div>`;
}

export async function loadBandEvents(btn = null) {
  await withBtn(btn, null, async () => {
    try {
      const d = await api("/api/band/events");
      state.bandEvents = d.events || [];
      renderBandEvents(state.bandEvents);
      if (btn) showToast("事件流已刷新", "ok");
    } catch (_) {}
  });
}

export async function loadLogs(btn = null) {
  await withBtn(btn, null, async () => {
    try {
      const d = await api("/api/logs?limit=25");
      document.getElementById("logs-feed").innerHTML = (d.logs || []).map((l) => `
        <div class="feed-item">
          <div class="feed-left"><span class="dot ${l.status === "ok" ? "ok" : "err"}"></span><span class="chip">${escapeHtml(l.source)}</span><strong>${escapeHtml(l.action)}</strong><span class="feed-detail">${escapeHtml(l.detail)}</span></div>
          <span class="feed-time">${escapeHtml((l.created_at || "").slice(5, 19))}</span>
        </div>`).join("") || `<div class="empty-state">暂无执行日志</div>`;
    } catch (_) {}
  });
}

export async function loadMcp() {
  try {
    const d = await api("/api/mcp-config");
    document.getElementById("mcp-json").textContent = JSON.stringify(d.config, null, 2);
  } catch (_) {}
}

export function copyMcp() {
  navigator.clipboard.writeText(document.getElementById("mcp-json").textContent);
  showToast("已复制 MCP JSON", "ok");
}
