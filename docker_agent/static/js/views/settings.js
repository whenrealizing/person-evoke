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
    document.getElementById("cfg-mon-en").checked = !!c.monitor_enabled;
    document.getElementById("cfg-study-en").checked = !!c.study_supervision_enabled;
    document.getElementById("cfg-interval").value = c.monitor_interval_min;
    document.getElementById("cfg-cooldown").value = c.alert_cooldown_min;
    document.getElementById("cfg-bat-low").value = c.battery_low_threshold;
    document.getElementById("cfg-hr-hi").value = c.hr_high_threshold;
    document.getElementById("cfg-hr-lo").value = c.hr_low_threshold;
    document.getElementById("cfg-sed-min").value = c.sedentary_alert_min;
    document.getElementById("cfg-act-start").value = c.active_hours_start;
    document.getElementById("cfg-act-end").value = c.active_hours_end;

    document.getElementById("cfg-mac-en").checked = c.mac_monitor_enabled !== false;
    document.getElementById("cfg-hud-en").checked = c.music_hud_enabled !== false;
    document.getElementById("cfg-grace-sec").value = c.distraction_grace_sec ?? 30;
    document.getElementById("cfg-whitelist").value = c.focus_whitelist || "";
    document.getElementById("cfg-blacklist").value = c.distraction_blacklist || "";
    document.getElementById("cfg-url-whitelist").value = c.focus_url_whitelist || "";
    document.getElementById("cfg-url-blacklist").value = c.distraction_url_blacklist || "";

    document.getElementById("cfg-w-city").value = c.weather_city || "Beijing";
    document.getElementById("cfg-w-auto").checked = c.weather_auto_sync !== false;
    document.getElementById("w-city").textContent = c.weather_city || "Beijing";
    if (c.active_scene) markSceneButtons?.(c.active_scene);
  } catch (_) {}
}

export async function saveMonitorConfig(btn) {
  await withBtn(btn, "保存中...", async () => {
    try {
      await api("/api/monitor/config", {
        method: "PUT",
        body: JSON.stringify({
          monitor_enabled: document.getElementById("cfg-mon-en").checked,
          study_supervision_enabled: document.getElementById("cfg-study-en").checked,
          monitor_interval_min: Number(document.getElementById("cfg-interval").value),
          alert_cooldown_min: Number(document.getElementById("cfg-cooldown").value),
          battery_low_threshold: Number(document.getElementById("cfg-bat-low").value),
          hr_high_threshold: Number(document.getElementById("cfg-hr-hi").value),
          hr_low_threshold: Number(document.getElementById("cfg-hr-lo").value),
          sedentary_alert_min: Number(document.getElementById("cfg-sed-min").value),
          active_hours_start: document.getElementById("cfg-act-start").value,
          active_hours_end: document.getElementById("cfg-act-end").value,
        }),
      });
      showToast("后台监控规则已保存", "ok");
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
    }
  });
}

export async function saveDistractionRules(btn, onUpdated) {
  await withBtn(btn, "保存中...", async () => {
    try {
      await api("/api/monitor/config", {
        method: "PUT",
        body: JSON.stringify({
          mac_monitor_enabled: document.getElementById("cfg-mac-en").checked,
          music_hud_enabled: document.getElementById("cfg-hud-en").checked,
          distraction_grace_sec: Number(document.getElementById("cfg-grace-sec").value || 30),
          focus_whitelist: document.getElementById("cfg-whitelist").value,
          distraction_blacklist: document.getElementById("cfg-blacklist").value,
          focus_url_whitelist: document.getElementById("cfg-url-whitelist").value,
          distraction_url_blacklist: document.getElementById("cfg-url-blacklist").value,
        }),
      });
      closeModal("modal-distract-rules");
      showToast("防摸鱼规则已生效", "ok");
      onUpdated?.();
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
    }
  });
}

export async function saveWeatherPrefs(btn, applyWeatherUI) {
  await withBtn(btn, "同步中...", async () => {
    try {
      const city = document.getElementById("cfg-w-city").value.trim() || "Beijing";
      const auto = document.getElementById("cfg-w-auto").checked;
      await api("/api/monitor/config", { method: "PUT", body: JSON.stringify({ weather_auto_sync: auto }) });
      const d = await api("/api/band/weather/sync", { method: "POST", body: JSON.stringify({ city }) });
      if (d.weather) applyWeatherUI?.(d.weather);
      showToast(`天气城市已设为 ${city} 并已同步手环`, "ok");
    } catch (e) {
      showToast("天气设置失败: " + e.message, "err");
    }
  });
}

export function applyHealthConfigToForm(cfg) {
  if (!cfg) return;
  if (cfg.spo2) {
    document.getElementById("hcfg-spo2-mode").value = String(cfg.spo2.mode ?? 0);
    document.getElementById("hcfg-spo2-low").value = cfg.spo2.alarm_low_enabled ? String(cfg.spo2.alarm_low_threshold || 90) : "0";
  }
  if (cfg.stress) {
    document.getElementById("hcfg-stress-all").checked = !!cfg.stress.all_day_tracking;
    document.getElementById("hcfg-stress-relax").checked = !!cfg.stress.relax_reminder_enabled;
  }
  if (cfg.heart_rate) {
    document.getElementById("hcfg-hr-interval").value = cfg.heart_rate.enabled ? String(cfg.heart_rate.interval ?? 0) : "-1";
    document.getElementById("hcfg-hr-adv").checked = !!cfg.heart_rate.advanced_sleep_monitoring;
  }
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

export async function saveHealthConfig(btn = null) {
  await withBtn(btn, "写入中...", async () => {
    try {
      const hrIv = Number(document.getElementById("hcfg-hr-interval").value);
      const spLow = Number(document.getElementById("hcfg-spo2-low").value);
      const payload = {
        spo2_mode: Number(document.getElementById("hcfg-spo2-mode").value),
        spo2_alarm_low_enabled: spLow > 0,
        spo2_alarm_low_threshold: spLow > 0 ? spLow : undefined,
        stress_all_day: document.getElementById("hcfg-stress-all").checked,
        stress_relax_reminder: document.getElementById("hcfg-stress-relax").checked,
        hr_enabled: hrIv >= 0,
        hr_interval: hrIv >= 0 ? hrIv : undefined,
        hr_advanced_sleep: document.getElementById("hcfg-hr-adv").checked,
      };
      const d = await api("/api/band/health/config", { method: "PUT", body: JSON.stringify(payload) });
      applyHealthConfigToForm(d.config);
      showToast("手环监测开关已写入生效", "ok");
      loadLogs();
    } catch (e) {
      showToast("写入体征配置失败: " + e.message, "err");
    }
  });
}

export function renderDayTimeline() {
  const on = document.getElementById("sed-on").checked;
  const loff = document.getElementById("sed-lunch-off").checked;
  const s = toMins(document.getElementById("sed-start").value);
  const e = toMins(document.getElementById("sed-end").value);
  const ls = toMins(document.getElementById("sed-lunch-start").value);
  const le = toMins(document.getElementById("sed-lunch-end").value);
  const act = document.getElementById("day-bar-active");
  const lunch = document.getElementById("day-bar-lunch");
  act.style.left = `${(s / 1440) * 100}%`;
  act.style.width = `${on && e > s ? ((e - s) / 1440) * 100 : 0}%`;
  lunch.style.left = `${(ls / 1440) * 100}%`;
  lunch.style.width = `${on && loff && le > ls ? ((le - ls) / 1440) * 100 : 0}%`;
}

export function applySedentaryToForm(s) {
  if (!s) return;
  document.getElementById("sed-on").checked = !!s.on;
  document.getElementById("sed-start").value = s.start_time || "09:00";
  document.getElementById("sed-end").value = s.end_time || "18:30";
  document.getElementById("sed-lunch-off").checked = !!s.no_disturb_lunch;
  document.getElementById("sed-lunch-start").value = s.lunch_start || "12:00";
  document.getElementById("sed-lunch-end").value = s.lunch_end || "14:00";
  document.getElementById("sed-stretch").value = s.stretch_guide ? String(s.stretch_guide) : "";
  renderDayTimeline();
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

export async function saveSedentary(btn) {
  await withBtn(btn, "写入中...", async () => {
    try {
      const sv = document.getElementById("sed-stretch").value;
      await api("/api/band/sedentary", {
        method: "PUT",
        body: JSON.stringify({
          on: document.getElementById("sed-on").checked,
          start_time: document.getElementById("sed-start").value,
          end_time: document.getElementById("sed-end").value,
          no_disturb_lunch: document.getElementById("sed-lunch-off").checked,
          lunch_start: document.getElementById("sed-lunch-start").value,
          lunch_end: document.getElementById("sed-lunch-end").value,
          stretch_guide: sv ? Number(sv) : null,
        }),
      });
      showToast("久坐提醒已写入手环", "ok");
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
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
