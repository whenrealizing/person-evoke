import {
  api,
  closeModal,
  escapeHtml,
  fmtDurMin,
  fmtMins,
  openModal,
  parseHhMmToMin,
  showToast,
  toDatetimeLocalVal,
  todayDateStr,
  withBtn,
} from "../api.js";
import { renderSparkline } from "../charts.js";
import {
  CAT_CHIP,
  CAT_TEXT,
  DEV_TYPE_ICON,
  SEG_STATE_CHIP,
  SEG_STATE_COLOR,
  SEG_STATE_TEXT,
  STRICT_TEXT,
  TASK_STATUS_TEXT,
  state,
} from "../store.js";

export function applyActivityCurrentUI(cur, streakSec) {
  if (!cur) return;
  const label = cur.display_label || cur.app_name || "未知应用";
  const cat = cur.category || "neutral";
  const catText = CAT_TEXT[cat] || cat;
  const catClass = "chip " + (CAT_CHIP[cat] || "");

  document.getElementById("home-mac-app").textContent = label;
  const hCat = document.getElementById("home-mac-cat");
  hCat.textContent = catText;
  hCat.className = catClass;

  document.getElementById("act-cur-app").textContent = label;
  const aCat = document.getElementById("act-cur-cat");
  aCat.textContent = catText;
  aCat.className = catClass;
  document.getElementById("act-cur-tab").textContent = cur.tab_title
    ? `${cur.tab_title}${cur.tab_url ? ` · ${cur.tab_url}` : ""}`
    : (cur.bundle_id || "--");

  if (streakSec != null) {
    const sc = document.getElementById("act-streak-chip");
    sc.textContent = `摸鱼连续 ${streakSec}s`;
    sc.className = "chip " + (streakSec > 0 ? "warn" : "");
  }
}

export async function loadActivitySummary() {
  try {
    const d = await api("/api/activity/summary");
    applyActivityCurrentUI(d.current_app, d.distraction_streak_sec);
    const fm = d.focus_minutes || 0;
    const dm = d.distraction_minutes || 0;
    const nm = d.neutral_minutes || 0;
    const tot = Math.max(0.1, fm + dm + nm);
    const ratio = d.focus_ratio_percent ?? 100;
    document.getElementById("m-focus-ratio").textContent = `${ratio}%`;
    document.getElementById("nav-pill-focus").textContent = `${ratio}%`;
    document.getElementById("act-focus-ratio").textContent = `${ratio}%`;
    document.getElementById("act-focus-min").textContent = fm.toFixed(1);
    document.getElementById("act-dist-min").textContent = dm.toFixed(1);
    document.getElementById("act-neu-min").textContent = nm.toFixed(1);
    document.getElementById("act-bar-focus").style.width = `${(fm / tot) * 100}%`;
    document.getElementById("act-bar-dist").style.width = `${(dm / tot) * 100}%`;
    document.getElementById("act-bar-neutral").style.width = `${(nm / tot) * 100}%`;
    document.getElementById("act-top-apps").innerHTML = (d.top_apps || []).map((a) => `
      <div class="feed-item">
        <div class="feed-left"><span class="chip ${CAT_CHIP[a.category] || ""}">${escapeHtml(CAT_TEXT[a.category] || a.category)}</span><strong>${escapeHtml(a.app_name)}</strong></div>
        <span class="feed-time">${a.minutes}m</span>
      </div>`).join("") || `<div class="empty-state" style="padding:14px;">暂无今日应用与网页统计</div>`;
  } catch (_) {}
}

export function getDeviceInfo(devId, fallbackName, fallbackType) {
  const m = state.devicesMap.get(devId);
  const dtype = (m && (m.effective_type || m.device_type)) || fallbackType || (devId === "mac-local" ? "desktop" : (devId.startsWith("apple-") ? "phone" : "device"));
  const dname = (m && m.display_name) || fallbackName || devId;
  return {
    device_id: devId,
    display_name: dname,
    device_type: dtype,
    icon: DEV_TYPE_ICON[dtype] || "🔹",
  };
}

export async function loadUnifiedContext() {
  try {
    const d = await api("/api/context/now");
    const devs = d.devices || [];
    state.devicesList = devs;
    state.devicesMap = new Map(devs.map((x) => [x.device_id, x]));

    const p = d.presence || {};
    const dotCls = p.state === "multi_device_active" ? "indigo" : ((p.state === "at_desk" || p.state === "mobile_active") ? "ok" : "warn");
    const locStr = d.location_label ? `📍 ${d.location_label}` : (d.router_mac ? `📍 未标记 (${d.router_mac.slice(-5)})` : "");
    const mac = d.mac || {};
    const macStr = mac.screen_locked
      ? "Mac 已锁屏"
      : (mac.status === "idle" ? `Mac 空闲 ${Math.round(mac.idle_sec || 0)}s` : `Mac: ${mac.display_label || mac.app_name || "--"}`);
    const fda = d.apple_shared_ready || {};
    const fdaStr = fda.fda_granted
      ? (d.focus_mode && d.focus_mode.active ? `Screen Time · 专注:${d.focus_mode.mode_name || d.focus_mode.mode_id}` : "Screen Time 已打通")
      : "Screen Time 待授权";
    const band = d.band || {};
    const bandParts = [];
    if (band.battery_percent != null) bandParts.push(`${band.battery_percent}%`);
    if (band.heart_rate_bpm != null) bandParts.push(`${band.heart_rate_bpm}bpm`);
    const bandStr = band.connected ? `⌚ ${bandParts.join(" · ") || "在线"}` : (bandParts.length ? `⌚ ${bandParts.join(" · ")} (离线)` : "");

    const parts = [
      `<span><i class="live-dot ${dotCls}"></i><strong style="color:var(--text-2); font-weight:600;">${escapeHtml(p.label || "检测中")}</strong></span>`,
      locStr ? `<span>${escapeHtml(locStr)}</span>` : "",
      `<span>${escapeHtml(macStr)}</span>`,
      `<span>${escapeHtml(fdaStr)}</span>`,
      bandStr ? `<span>${escapeHtml(bandStr)}</span>` : "",
    ].filter(Boolean);
    document.getElementById("ctx-meta-line").innerHTML = parts.join(`<span class="ctx-meta-sep">·</span>`);

    const activeCount = devs.filter((dev) => !dev.hidden && (dev.active_today || dev.is_recently_active || dev.status === "online" || dev.status === "active")).length;
    const inactiveCount = devs.length - activeCount;
    const mgrBtn = document.getElementById("btn-devices-mgr");
    if (mgrBtn) {
      mgrBtn.textContent = inactiveCount > 0 ? `设备管理 (+${inactiveCount})` : "设备管理";
    }
  } catch (_) {}
}

export async function openDevicesModal() {
  openModal("modal-devices");
  const listEl = document.getElementById("devices-modal-list");
  listEl.innerHTML = `<div class="empty-state" style="padding:14px;">加载设备列表中...</div>`;
  try {
    const d = await api("/api/devices");
    const devs = d.devices || [];
    state.devicesList = devs;
    state.devicesMap = new Map(devs.map((x) => [x.device_id, x]));
    if (!devs.length) {
      listEl.innerHTML = `<div class="empty-state">暂无已发现设备</div>`;
      return;
    }
    listEl.innerHTML = devs.map((dev) => {
      const icon = DEV_TYPE_ICON[dev.effective_type || dev.device_type] || "🔹";
      const curType = dev.custom_type || dev.effective_type || dev.device_type || "phone";
      const actTxt = dev.today_active_min > 0 ? `今日活跃 ${fmtMins(dev.today_active_min)}` : "今日无活动";
      const lastTxt = dev.last_activity_at ? `最近 ${dev.last_activity_at.slice(5, 16)}` : "暂无记录";
      return `
        <div class="dev-mgr-row" data-dev-id="${escapeHtml(dev.device_id)}">
          <div class="col" style="gap: 4px; min-width: 0;">
            <div class="row" style="gap: 6px;">
              <span>${icon}</span>
              <input class="dev-alias-input" value="${escapeHtml(dev.alias || "")}" placeholder="${escapeHtml(dev.display_name || dev.name)}" style="padding: 6px 9px; font-size: 12.5px;" />
            </div>
            <div class="card-sub" style="font-size: 11px;">ID: ${escapeHtml(dev.device_id)} · ${actTxt} · ${lastTxt}</div>
          </div>
          <select class="dev-type-select" style="padding: 6px 8px; font-size: 12px;">
            <option value="desktop" ${curType === "desktop" ? "selected" : ""}>💻 电脑</option>
            <option value="phone" ${curType === "phone" ? "selected" : ""}>📱 手机</option>
            <option value="tablet" ${curType === "tablet" ? "selected" : ""}>📟 平板</option>
            <option value="wearable" ${curType === "wearable" ? "selected" : ""}>⌚ 手环</option>
          </select>
          <label class="row" style="gap: 5px; font-size: 12px; color: var(--muted); cursor: pointer;">
            <input type="checkbox" class="dev-hidden-chk" ${dev.hidden ? "checked" : ""} style="width: auto;" />
            隐藏
          </label>
          <button type="button" class="btn btn-primary btn-sm" onclick="saveDeviceMeta('${escapeHtml(dev.device_id)}', this)">保存</button>
        </div>`;
    }).join("");
  } catch (e) {
    listEl.innerHTML = `<div class="empty-state">加载失败: ${escapeHtml(e.message)}</div>`;
  }
}

export async function saveDeviceMeta(deviceId, btn) {
  const row = btn.closest(".dev-mgr-row");
  if (!row) return;
  const alias = row.querySelector(".dev-alias-input")?.value || "";
  const custom_type = row.querySelector(".dev-type-select")?.value || "";
  const hidden = Boolean(row.querySelector(".dev-hidden-chk")?.checked);
  await withBtn(btn, "保存中...", async () => {
    try {
      await api(`/api/devices/${encodeURIComponent(deviceId)}`, {
        method: "PATCH",
        body: JSON.stringify({ alias, custom_type, hidden }),
      });
      showToast("设备配置已更新", "ok");
      await loadUnifiedContext();
      await loadDailyTimeline();
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
    }
  });
}

export function setTimelineDeviceFilter(filterVal) {
  state.timelineDeviceFilter = filterVal || "all";
  renderDailyTimeline();
}

export function setTimelineViewMode(mode) {
  state.timelineViewMode = mode || "cluster";
  document.querySelectorAll("#ctx-timeline-view-seg .seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.view === state.timelineViewMode);
  });
  renderDailyTimeline();
}

export function setTimelineZoom(zoom) {
  state.timelineZoom = zoom || "active";
  document.querySelectorAll("#ctx-swimlane-zoom .seg-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.zoom === state.timelineZoom);
  });
  renderSwimlaneTimeline(state.timelineData);
}

export function toggleTimelineIdle() {
  state.timelineShowIdle = !state.timelineShowIdle;
  const btn = document.getElementById("btn-toggle-idle");
  if (btn) btn.classList.toggle("active", state.timelineShowIdle);
  renderDailyTimeline();
}

export function hideSwimlaneTooltip() {
  const tip = document.getElementById("swimlane-tooltip");
  if (tip) tip.classList.add("hidden");
}

export function showSwimlaneTooltip(ev, segIdx) {
  const tip = document.getElementById("swimlane-tooltip");
  const meta = state._swimlaneSegMeta[segIdx];
  if (!tip || !meta) return;
  const devInfo = getDeviceInfo(meta.primary_device, meta.device_name, meta.device_type);
  const t1 = (meta.started_at || "").slice(11, 16);
  const t2 = (meta.ended_at || "").slice(11, 16);
  const hrStr = meta.meta && meta.meta.avg_hr ? ` · 心率 ${meta.meta.avg_hr}bpm` : "";
  const locStr = meta.location_label ? ` · @${meta.location_label}` : "";
  const concStr = meta.concurrentWith && meta.concurrentWith.length
    ? `<div style="margin-top:4px; color:#a5b4fc;">⚡ 并行设备: ${escapeHtml(meta.concurrentWith.join(" + "))}</div>`
    : "";
  tip.innerHTML = `
    <div style="font-weight:700;">${devInfo.icon} ${escapeHtml(devInfo.display_name)} · ${escapeHtml(SEG_STATE_TEXT[meta.state] || meta.state)}</div>
    <div style="margin-top:2px;">${escapeHtml(meta.title)}</div>
    <div style="margin-top:2px; color:var(--muted); font-size:11px;">${t1}–${t2} (${meta.duration_min}m)${escapeHtml(locStr)}${escapeHtml(hrStr)}</div>
    ${concStr}
  `;
  tip.classList.remove("hidden");
  const pad = 12;
  const rect = tip.getBoundingClientRect();
  let left = ev.clientX + 14;
  let top = ev.clientY - rect.height - 10;
  if (left + rect.width > window.innerWidth - pad) left = ev.clientX - rect.width - 14;
  if (top < pad) top = ev.clientY + 14;
  tip.style.left = `${Math.max(pad, left)}px`;
  tip.style.top = `${Math.max(pad, top)}px`;
}

export function renderSwimlaneTimeline(d) {
  const wrap = document.getElementById("ctx-swimlane-body");
  if (!wrap) return;
  hideSwimlaneTooltip();
  const tracks = (d && d.device_tracks) || [];
  const sleepWindows = (d && d.sleep_windows) || [];
  if (!tracks.length) {
    wrap.innerHTML = `<div class="empty-state" style="padding:14px;">暂无多设备活动轨迹</div>`;
    return;
  }

  const showIdle = Boolean(state.timelineShowIdle);
  let activeMinM = 1440, activeMaxM = 0, anyMinM = 1440, anyMaxM = 0;
  tracks.forEach((t) => {
    (t.segments || []).forEach((s) => {
      const sM = parseHhMmToMin(s.started_at);
      const eM = parseHhMmToMin(s.ended_at);
      if (sM < anyMinM) anyMinM = sM;
      if (eM > anyMaxM) anyMaxM = eM;
      if (s.state !== "idle_or_away") {
        if (sM < activeMinM) activeMinM = sM;
        if (eM > activeMaxM) activeMaxM = eM;
      }
    });
  });
  if (activeMaxM <= activeMinM) {
    activeMinM = anyMinM;
    activeMaxM = anyMaxM;
  }

  const isToday = ((d && d.date) || todayDateStr()) === todayDateStr();
  const now = new Date();
  const nowMin = now.getHours() * 60 + now.getMinutes() + now.getSeconds() / 60;

  let rangeStart = 0, rangeEnd = 1440;
  if (state.timelineZoom === "3h") {
    const refEnd = isToday ? Math.max(nowMin, activeMaxM) : activeMaxM;
    rangeEnd = Math.min(1440, Math.max(180, Math.ceil(refEnd / 15) * 15));
    rangeStart = Math.max(0, rangeEnd - 180);
  } else if (state.timelineZoom === "awake" && sleepWindows.length) {
    const lastSleepEnd = Math.max(...sleepWindows.map((w) => parseHhMmToMin(w.ended_at)));
    rangeStart = Math.max(0, Math.floor((lastSleepEnd - 15) / 30) * 30);
    const endTarget = isToday ? Math.max(activeMaxM, nowMin) : activeMaxM;
    rangeEnd = Math.min(1440, Math.ceil(endTarget / 30) * 30);
    if (rangeEnd - rangeStart < 90) rangeEnd = Math.min(1440, rangeStart + 90);
  } else if (state.timelineZoom === "active" || state.timelineZoom === "awake") {
    const minRef = showIdle ? Math.min(activeMinM, anyMinM) : activeMinM;
    const maxRef = showIdle ? Math.max(activeMaxM, anyMaxM) : activeMaxM;
    rangeStart = Math.max(0, Math.floor(minRef / 60) * 60);
    const endTarget = isToday ? Math.max(maxRef, nowMin) : maxRef;
    rangeEnd = Math.min(1440, Math.ceil(endTarget / 60) * 60);
    if (rangeEnd - rangeStart < 120) {
      rangeStart = Math.max(0, rangeEnd - 120);
      if (rangeEnd - rangeStart < 120) rangeEnd = Math.min(1440, rangeStart + 120);
    }
  }
  const span = Math.max(30, rangeEnd - rangeStart);

  const W = 920;
  const labelW = 196;
  const padR = 16;
  const plotW = W - labelW - padR;
  const rowH = 40;
  const topPad = 24;
  const botPad = 12;
  const H = topPad + tracks.length * rowH + botPad;
  const xOf = (m) => labelW + ((Math.max(rangeStart, Math.min(rangeEnd, m)) - rangeStart) / span) * plotW;

  const defsSvg = `<defs><clipPath id="swimlane-lbl-clip"><rect x="6" y="0" width="${labelW - 62}" height="${H}" /></clipPath></defs>`;

  const stepMin = span <= 210 ? 30 : (span <= 540 ? 60 : (span <= 960 ? 120 : 180));
  const firstTick = Math.ceil(rangeStart / stepMin) * stepMin;
  let gridSvg = "";
  for (let m = firstTick; m <= rangeEnd; m += stepMin) {
    const x = xOf(m).toFixed(1);
    const hh = String(Math.floor(m / 60) % 24).padStart(2, "0");
    const mm = String(Math.floor(m % 60)).padStart(2, "0");
    const lbl = m === 1440 ? "24:00" : `${hh}:${mm}`;
    gridSvg += `<line x1="${x}" y1="${topPad - 4}" x2="${x}" y2="${H - botPad}" stroke="rgba(255,255,255,0.05)" stroke-width="1" />`;
    gridSvg += `<text x="${x}" y="14" fill="#7e8da6" font-size="10.5" text-anchor="middle">${lbl}</text>`;
  }

  let sleepSvg = "";
  sleepWindows.forEach((sw) => {
    const sM = parseHhMmToMin(sw.started_at);
    const eM = parseHhMmToMin(sw.ended_at);
    if (eM <= rangeStart || sM >= rangeEnd) return;
    const x1 = xOf(sM);
    const x2 = xOf(eM);
    const w = Math.max(2, x2 - x1);
    sleepSvg += `<rect x="${x1.toFixed(1)}" y="${topPad}" width="${w.toFixed(1)}" height="${tracks.length * rowH}" fill="rgba(99, 102, 241, 0.08)" rx="4" />`;
    sleepSvg += `<line x1="${x1.toFixed(1)}" y1="${topPad}" x2="${(x1 + w).toFixed(1)}" y2="${topPad}" stroke="rgba(129, 140, 248, 0.45)" stroke-width="1.5" stroke-dasharray="3 2" />`;
    if (w >= 95) {
      const slLabel = `🌙 睡眠 ${(sw.started_at || "").slice(11, 16)}–${(sw.ended_at || "").slice(11, 16)}`;
      sleepSvg += `<text x="${(x1 + 8).toFixed(1)}" y="${topPad + 13}" fill="rgba(165, 180, 252, 0.72)" font-size="10">${escapeHtml(slLabel)}</text>`;
    }
  });

  const cws = (d && d.concurrent_windows) || [];
  let cwSvg = "";
  cws.forEach((cw) => {
    const sM = parseHhMmToMin(cw.started_at);
    const eM = parseHhMmToMin(cw.ended_at);
    if (eM <= rangeStart || sM >= rangeEnd) return;
    const x1 = xOf(sM);
    const x2 = xOf(eM);
    const w = Math.max(2, x2 - x1);
    cwSvg += `<rect x="${x1.toFixed(1)}" y="${topPad}" width="${w.toFixed(1)}" height="${tracks.length * rowH}" fill="rgba(129, 140, 248, 0.14)" rx="3" />`;
    cwSvg += `<line x1="${x1.toFixed(1)}" y1="${topPad}" x2="${(x1 + w).toFixed(1)}" y2="${topPad}" stroke="#818cf8" stroke-width="2" />`;
  });

  state._swimlaneSegMeta = [];
  let rowsSvg = "";
  const activeFilter = state.timelineDeviceFilter;
  tracks.forEach((tr, rIdx) => {
    const y = topPad + rIdx * rowH;
    const devInfo = getDeviceInfo(tr.device_id, tr.display_name, tr.device_type);
    const isDimmed = (
      (activeFilter === "mac" && tr.device_id !== "mac-local") ||
      (activeFilter === "phone" && devInfo.device_type !== "phone") ||
      (activeFilter === "tablet" && devInfo.device_type !== "tablet") ||
      (!["all", "concurrent", "mac", "phone", "tablet"].includes(activeFilter) && activeFilter !== tr.device_id)
    );
    const rowOpacity = isDimmed ? "0.32" : "1";

    rowsSvg += `<g opacity="${rowOpacity}">`;
    rowsSvg += `<rect x="0" y="${y + 3}" width="${W}" height="${rowH - 6}" rx="8" fill="rgba(255,255,255,0.018)" />`;
    if (rIdx > 0) {
      rowsSvg += `<line x1="${labelW}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="rgba(255,255,255,0.035)" stroke-width="1" />`;
    }
    rowsSvg += `<g clip-path="url(#swimlane-lbl-clip)"><text x="10" y="${y + rowH / 2 + 4}" fill="#e2e8f0" font-size="12" font-weight="600" style="cursor:pointer" data-filter-dev="${escapeHtml(tr.device_id)}">${devInfo.icon} ${escapeHtml(devInfo.display_name)}</text></g>`;
    rowsSvg += `<text x="${labelW - 10}" y="${y + rowH / 2 + 3.5}" fill="#7e8da6" font-size="10.5" text-anchor="end">${fmtMins(tr.active_minutes)}</text>`;

    (tr.segments || []).forEach((seg) => {
      if (!showIdle && seg.state === "idle_or_away") return;
      const sM = parseHhMmToMin(seg.started_at);
      const eM = parseHhMmToMin(seg.ended_at);
      if (eM <= rangeStart || sM >= rangeEnd) return;
      const x1 = xOf(sM);
      const x2 = xOf(eM);
      const w = Math.max(3, x2 - x1);
      const color = SEG_STATE_COLOR[seg.state] || "#38bdf8";

      const concDevs = [];
      cws.forEach((cw) => {
        const cs = parseHhMmToMin(cw.started_at);
        const ce = parseHhMmToMin(cw.ended_at);
        if (cs < eM && ce > sM) {
          (cw.devices || []).forEach((cd) => {
            if (cd.device_id !== tr.device_id && !concDevs.includes(cd.display_name)) {
              concDevs.push(cd.display_name);
            }
          });
        }
      });

      const segIdx = state._swimlaneSegMeta.length;
      state._swimlaneSegMeta.push({ ...seg, concurrentWith: concDevs });
      rowsSvg += `<rect class="swimlane-seg-rect" data-seg-idx="${segIdx}" x="${x1.toFixed(1)}" y="${y + 11}" width="${w.toFixed(1)}" height="${rowH - 22}" rx="5" fill="${color}" />`;
    });
    rowsSvg += `</g>`;
  });

  let nowSvg = "";
  if (isToday && nowMin >= rangeStart && nowMin <= rangeEnd) {
    const nx = xOf(nowMin).toFixed(1);
    nowSvg = `<circle cx="${nx}" cy="${topPad - 4}" r="3" fill="#f59e0b" /><line x1="${nx}" y1="${topPad - 4}" x2="${nx}" y2="${H - botPad}" stroke="#f59e0b" stroke-width="1.5" stroke-dasharray="3 3" />`;
  }

  wrap.innerHTML = `<svg viewBox="0 0 ${W} ${H}" style="width:100%; min-width:580px; height:${H}px; display:block;">${defsSvg}${gridSvg}${sleepSvg}${cwSvg}${rowsSvg}${nowSvg}</svg>`;

  wrap.querySelectorAll(".swimlane-seg-rect").forEach((el) => {
    const idx = parseInt(el.dataset.segIdx, 10);
    el.addEventListener("mouseenter", (ev) => showSwimlaneTooltip(ev, idx));
    el.addEventListener("mousemove", (ev) => showSwimlaneTooltip(ev, idx));
    el.addEventListener("mouseleave", hideSwimlaneTooltip);
    el.addEventListener("click", () => {
      const meta = state._swimlaneSegMeta[idx];
      if (meta && meta.primary_device) setTimelineDeviceFilter(meta.primary_device);
    });
  });
  wrap.querySelectorAll("[data-filter-dev]").forEach((el) => {
    el.addEventListener("click", () => {
      const did = el.dataset.filterDev;
      setTimelineDeviceFilter(state.timelineDeviceFilter === did ? "all" : did);
    });
  });
}

export function renderDailyTimeline() {
  const d = state.timelineData;
  if (!d) return;
  const allSegs = d.segments || [];
  const tracks = d.device_tracks || [];
  const devSummaries = d.device_summaries || [];
  const wcs = d.wall_clock_summary || {};
  const cws = d.concurrent_windows || [];
  const sleepWindows = d.sleep_windows || [];
  const clusters = d.merged_clusters || [];
  const showIdle = Boolean(state.timelineShowIdle);

  const activeMin = wcs.active_min ?? 0;
  const focusMin = wcs.focus_min ?? 0;
  const neutralMin = wcs.neutral_min ?? 0;
  const distMin = wcs.distraction_min ?? 0;
  const idleMin = wcs.idle_min ?? 0;
  const concMin = wcs.concurrent_min ?? 0;
  const sleepMin = wcs.sleep_min ?? 0;

  document.getElementById("kpi-active-val").textContent = activeMin > 0 ? fmtMins(activeMin) : "0m";
  document.getElementById("kpi-focus-ratio").textContent = (focusMin + distMin) > 0 ? `专注度 ${wcs.focus_ratio_pct ?? 100}%` : "暂无分心";
  const activeParts = [];
  if (focusMin > 0) activeParts.push(`专注 ${fmtMins(focusMin)}`);
  if (neutralMin > 0) activeParts.push(`中性 ${fmtMins(neutralMin)}`);
  if (distMin > 0) activeParts.push(`分心 ${fmtMins(distMin)}`);
  document.getElementById("kpi-active-sub").textContent = activeParts.join(" · ") || "暂无活跃记录";

  const barEl = document.getElementById("ctx-state-bar");
  if (barEl) {
    const totalActiveBar = Math.max(1, focusMin + neutralMin + distMin);
    const segsBar = barEl.children;
    segsBar[0].style.width = `${(focusMin / totalActiveBar) * 100}%`;
    segsBar[1].style.width = `${(neutralMin / totalActiveBar) * 100}%`;
    segsBar[2].style.width = `${(distMin / totalActiveBar) * 100}%`;
  }

  document.getElementById("kpi-concurrent-val").textContent = fmtMins(concMin);
  document.getElementById("kpi-concurrent-sub").textContent = concMin > 0
    ? `占活跃 ${wcs.concurrent_ratio_pct || 0}% · ${cws.length} 次多端重叠`
    : "今日暂无多端同时操作";

  const maxDevMin = Math.max(1, ...devSummaries.map((ds) => ds.active_minutes || 0));
  document.getElementById("kpi-devices-bars").innerHTML = devSummaries.map((ds) => {
    const info = getDeviceInfo(ds.device_id, ds.display_name, ds.device_type);
    const pct = Math.max(4, Math.round(((ds.active_minutes || 0) / maxDevMin) * 100));
    const isActive = state.timelineDeviceFilter === ds.device_id;
    const barColor = info.device_type === "desktop" ? "#38bdf8" : (info.device_type === "tablet" ? "#a78bfa" : "#f59e0b");
    return `
      <div class="dev-bar-row ${isActive ? "active" : ""}" onclick="setTimelineDeviceFilter(window.__evokeState.timelineDeviceFilter === '${escapeHtml(ds.device_id)}' ? 'all' : '${escapeHtml(ds.device_id)}')">
        <span style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${info.icon} ${escapeHtml(info.display_name)}</span>
        <div class="dev-mini-track"><div class="dev-mini-fill" style="width:${pct}%; background:${barColor};"></div></div>
        <span style="font-variant-numeric:tabular-nums; color:var(--text-2);">${fmtMins(ds.active_minutes)}</span>
      </div>`;
  }).join("") || `<div class="kpi-sub">暂无设备活动</div>`;

  const sleepBadge = document.getElementById("kpi-sleep-badge");
  if (sleepWindows.length > 0) {
    const sw = sleepWindows[0];
    const totalShow = sw.total_minutes ? fmtMins(sw.total_minutes) : fmtMins(sleepMin);
    document.getElementById("kpi-rhythm-val").textContent = `🌙 ${totalShow}`;
    if (sleepBadge) sleepBadge.textContent = `${(sw.bed_at || "").slice(11, 16)}–${(sw.wakeup_at || "").slice(11, 16)}`;
    document.getElementById("kpi-rhythm-sub").textContent = idleMin > 0
      ? `清醒空闲 ${fmtMins(idleMin)}`
      : "手环已记录完整睡眠节律";
  } else {
    document.getElementById("kpi-rhythm-val").textContent = idleMin > 0 ? fmtMins(idleMin) : "规律";
    if (sleepBadge) sleepBadge.textContent = "清醒空闲";
    document.getElementById("kpi-rhythm-sub").textContent = "当日暂无手环睡眠记录";
  }

  renderSwimlaneTimeline(d);

  const phoneTracks = tracks.filter((t) => getDeviceInfo(t.device_id, t.display_name, t.device_type).device_type === "phone");
  const tabletTracks = tracks.filter((t) => getDeviceInfo(t.device_id, t.display_name, t.device_type).device_type === "tablet");

  const filterBtns = [{ key: "all", label: "全部" }];
  if (cws.length > 0) filterBtns.push({ key: "concurrent", label: `⚡ 并行 (${cws.length})` });
  if (phoneTracks.length >= 2) filterBtns.push({ key: "phone", label: "📱 全部手机" });
  if (tabletTracks.length >= 2) filterBtns.push({ key: "tablet", label: "📟 全部平板" });
  tracks.forEach((tr) => {
    const info = getDeviceInfo(tr.device_id, tr.display_name, tr.device_type);
    if (!filterBtns.some((b) => b.key === tr.device_id)) {
      filterBtns.push({ key: tr.device_id, label: `${info.icon} ${info.display_name}` });
    }
  });

  if (!filterBtns.some((b) => b.key === state.timelineDeviceFilter)) {
    state.timelineDeviceFilter = "all";
  }

  const segEl = document.getElementById("ctx-timeline-device-seg");
  if (segEl) {
    segEl.innerHTML = "";
    filterBtns.forEach((b) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "seg-btn" + (state.timelineDeviceFilter === b.key ? " active" : "");
      btn.dataset.filter = b.key;
      btn.textContent = b.label;
      btn.onclick = () => setTimelineDeviceFilter(b.key);
      segEl.appendChild(btn);
    });
  }

  const f = state.timelineDeviceFilter;
  const listEl = document.getElementById("ctx-timeline-list");
  const emptyMsg = f !== "all"
    ? "该筛选条件下当日暂无时间轴记录"
    : "暂无融合时间轴记录（等待后台采集切片）";
  const dotColorOf = (st) => SEG_STATE_COLOR[st] || "#38bdf8";

  const useCluster = state.timelineViewMode === "cluster" && (f === "all" || f === "concurrent") && clusters.length > 0;
  if (useCluster) {
    const filteredClusters = clusters.slice().reverse().filter((c) => {
      if (!showIdle && c.state === "idle_or_away") return false;
      if (f === "concurrent" && !c.is_concurrent) return false;
      return true;
    });
    listEl.innerHTML = filteredClusters.map((c) => {
      const t1 = (c.started_at || "").slice(11, 16);
      const t2 = (c.ended_at || "").slice(11, 16);
      const loc = c.location_label ? ` · @${c.location_label}` : "";
      const hr = c.meta && c.meta.avg_hr ? ` · ${c.meta.avg_hr}bpm` : "";
      if (c.is_concurrent) {
        const devBadges = (c.devices || []).map((dv) => {
          const info = getDeviceInfo(dv.device_id, dv.display_name, dv.device_type);
          return `${info.icon} ${info.display_name}`;
        }).join(" + ");
        const subHtml = (c.items || []).map((it) => {
          const info = getDeviceInfo(it.primary_device, it.device_name, it.device_type);
          const it1 = (it.started_at || "").slice(11, 16);
          const it2 = (it.ended_at || "").slice(11, 16);
          return `
            <div class="cluster-sub-item">
              <div class="row" style="gap: 7px; min-width: 0; flex: 1;">
                <span class="tl-dot" style="background:${dotColorOf(it.state)};"></span>
                <span style="color:var(--muted);">${info.icon} ${escapeHtml(info.display_name)}</span>
                <strong style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(it.title)}</strong>
              </div>
              <span class="tl-dur">${it1}–${it2} (${it.duration_min}m)</span>
            </div>`;
        }).join("");
        return `
          <div class="cluster-card">
            <div class="cluster-head">
              <div class="row" style="gap: 7px; min-width: 0;">
                <span class="chip indigo">⚡ 多端并行</span>
                <span class="chip ${SEG_STATE_CHIP[c.state] || ""}">${escapeHtml(SEG_STATE_TEXT[c.state] || c.state)}</span>
                <strong style="font-size: 12.5px;">${escapeHtml(devBadges)}</strong>
                <span class="card-sub">${escapeHtml(loc)}${escapeHtml(hr)}</span>
              </div>
              <span class="tl-dur">${t1}–${t2} (跨度 ${c.duration_min}m · 重叠 ${c.overlap_min}m)</span>
            </div>
            <div class="cluster-sub-list">${subHtml}</div>
          </div>`;
      }
      const info = getDeviceInfo(c.primary_device, c.device_name, c.device_type);
      return `
        <div class="tl-row">
          <span class="tl-time">${t1}–${t2}</span>
          <span class="tl-dot" style="background:${dotColorOf(c.state)};" title="${escapeHtml(SEG_STATE_TEXT[c.state] || c.state)}"></span>
          <div class="row" style="gap: 7px; min-width: 0; flex-wrap: nowrap;">
            <span style="color:var(--muted); white-space:nowrap;">${info.icon} ${escapeHtml(info.display_name)}</span>
            <strong style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(c.title)}</strong>
            <span class="card-sub" style="white-space:nowrap;">${escapeHtml(loc)}${escapeHtml(hr)}</span>
          </div>
          <span class="tl-dur">${c.duration_min}m</span>
        </div>`;
    }).join("") || `<div class="empty-state" style="padding:14px;">${emptyMsg}</div>`;
    return;
  }

  const segs = allSegs.slice().reverse().filter((s) => {
    if (!showIdle && s.state === "idle_or_away") return false;
    const pd = s.primary_device || "";
    const info = getDeviceInfo(pd, s.device_name, s.device_type);
    if (f === "all") return true;
    if (f === "concurrent") {
      const sM = parseHhMmToMin(s.started_at), eM = parseHhMmToMin(s.ended_at);
      return cws.some((cw) => parseHhMmToMin(cw.started_at) < eM && parseHhMmToMin(cw.ended_at) > sM);
    }
    if (f === "mac") return pd === "mac-local";
    if (f === "phone") return info.device_type === "phone";
    if (f === "tablet") return info.device_type === "tablet";
    return pd === f;
  });

  listEl.innerHTML = segs.map((s) => {
    const info = getDeviceInfo(s.primary_device, s.device_name, s.device_type);
    const t1 = (s.started_at || "").slice(11, 16);
    const t2 = (s.ended_at || "").slice(11, 16);
    const loc = s.location_label ? ` · @${s.location_label}` : "";
    const hr = s.meta && s.meta.avg_hr ? ` · ${s.meta.avg_hr}bpm` : "";
    return `
      <div class="tl-row">
        <span class="tl-time">${t1}–${t2}</span>
        <span class="tl-dot" style="background:${dotColorOf(s.state)};" title="${escapeHtml(SEG_STATE_TEXT[s.state] || s.state)}"></span>
        <div class="row" style="gap: 7px; min-width: 0; flex-wrap: nowrap;">
          <span style="color:var(--muted); white-space:nowrap;">${info.icon} ${escapeHtml(info.display_name)}</span>
          <strong style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(s.title)}</strong>
          <span class="card-sub" style="white-space:nowrap;">${escapeHtml(loc)}${escapeHtml(hr)}</span>
        </div>
        <span class="tl-dur">${s.duration_min}m</span>
      </div>`;
  }).join("") || `<div class="empty-state" style="padding:14px;">${emptyMsg}</div>`;
}

export async function loadDailyTimeline() {
  const dateInput = document.getElementById("ctx-timeline-date");
  if (dateInput && !dateInput.value) dateInput.value = todayDateStr();
  const targetDate = (dateInput && dateInput.value) ? dateInput.value : todayDateStr();
  try {
    const d = await api(`/api/timeline?date=${encodeURIComponent(targetDate)}&rebuild=1`);
    state.timelineData = d;
    renderDailyTimeline();
  } catch (_) {}
}

export async function labelCurrentPlace() {
  const label = prompt("请输入当前网络环境的地点名称（如：家、公司、工作室）：", "家");
  if (!label || !label.trim()) return;
  try {
    const d = await api("/api/places", { method: "POST", body: JSON.stringify({ label: label.trim() }) });
    showToast(`已绑定当前路由器 (${d.router_mac}) 为「${d.label}」`, "ok");
    await loadUnifiedContext();
    await loadDailyTimeline();
  } catch (e) {
    showToast("标记地点失败: " + e.message, "err");
  }
}

export async function loadStudyTasks(onRendered) {
  const d = await api("/api/study/tasks");
  state.tasks.clear();
  const tasks = d.tasks || [];
  const pendingCount = tasks.filter((t) => t.status !== "completed").length;
  const pill = document.getElementById("tasks-count-pill");
  if (pill) {
    pill.textContent = tasks.length === 0 ? "0 待办" : (pendingCount > 0 ? `${pendingCount} 待办` : "全部完成");
    pill.className = "chip " + (pendingCount > 0 ? "warn" : (tasks.length > 0 ? "ok" : ""));
  }
  document.getElementById("tasks-list").innerHTML = tasks.map((t) => {
    state.tasks.set(t.id, t);
    const cls = t.status === "overdue" ? "danger-left" : (t.status === "active" ? "accent-left" : "");
    return `
      <div class="row-card ${cls}">
        <div style="min-width:0; flex:1;">
          <div class="row" style="gap: 7px;">
            <strong>${escapeHtml(t.title)}</strong>
            <span class="chip blue">${escapeHtml(t.subject)}</span>
            <span class="chip ${t.status === "overdue" ? "err" : (t.status === "completed" ? "ok" : "warn")}">${TASK_STATUS_TEXT[t.status] || t.status}</span>
          </div>
          <div class="card-sub" style="margin-top:4px;">预计 ${t.planned_minutes}m · ${t.deadline ? `截止 ${escapeHtml(t.deadline)}` : "无截止"} · ${STRICT_TEXT[t.strictness] || t.strictness}</div>
        </div>
        <div class="row" style="gap: 6px;">
          ${t.status !== "completed" ? `<button class="btn btn-primary btn-sm" onclick="startTaskFocus(${t.id}, this)">专注</button>` : ""}
          ${t.status !== "completed" ? `<button class="btn btn-ok btn-sm" onclick="completeStudyTask(${t.id})">完成</button>` : ""}
          <button class="btn btn-sm" onclick="openTaskModal(${t.id})">编辑</button>
          <button class="btn btn-danger btn-sm" onclick="deleteStudyTask(${t.id})">删</button>
        </div>
      </div>`;
  }).join("") || `<div class="empty-state" style="padding: 14px;">暂无学习任务，点击右上角「+ 新建任务」</div>`;
  onRendered?.();
}

export function openTaskModal(id = null) {
  state.editingTaskId = id;
  const t = id !== null ? state.tasks.get(id) : null;
  document.getElementById("task-modal-title").textContent = t ? `编辑任务 #${id}` : "新建学习任务";
  document.getElementById("task-title").value = t ? t.title : "";
  document.getElementById("task-subject").value = t ? (t.subject || "通用学习") : "通用学习";
  document.getElementById("task-mins").value = t ? t.planned_minutes : 45;
  document.getElementById("task-deadline").value = t ? toDatetimeLocalVal(t.deadline) : "";
  document.getElementById("task-strictness").value = t ? (t.strictness || "normal") : "normal";
  openModal("modal-task");
}

export async function submitStudyTask(btn, hooks = {}) {
  const title = document.getElementById("task-title").value.trim();
  if (!title) return showToast("请输入任务名称", "err");
  const prev = state.editingTaskId !== null ? state.tasks.get(state.editingTaskId) : null;
  const body = {
    title,
    subject: document.getElementById("task-subject").value.trim() || "通用学习",
    planned_minutes: Number(document.getElementById("task-mins").value || 45),
    deadline: document.getElementById("task-deadline").value,
    strictness: document.getElementById("task-strictness").value,
    status: prev ? prev.status : "pending",
  };
  await withBtn(btn, "保存中...", async () => {
    try {
      if (state.editingTaskId !== null) {
        await api(`/api/study/tasks/${state.editingTaskId}`, { method: "PUT", body: JSON.stringify(body) });
      } else {
        await api("/api/study/tasks", { method: "POST", body: JSON.stringify(body) });
      }
      closeModal("modal-task");
      showToast("学习任务已保存", "ok");
      hooks.loadStudyTasks?.();
      hooks.refreshHealth?.();
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
    }
  });
}

export async function deleteStudyTask(id, hooks = {}) {
  try {
    await api(`/api/study/tasks/${id}`, { method: "DELETE" });
    showToast("任务已删除", "ok");
    hooks.loadStudyTasks?.();
    hooks.refreshHealth?.();
  } catch (e) {
    showToast("删除失败: " + e.message, "err");
  }
}

export function setChartMetric(m) {
  state.chartMetric = m;
  document.querySelectorAll("#chart-metric-seg .seg-btn").forEach((b) => b.classList.toggle("active", b.dataset.m === m));
  renderSparkline();
}

export async function collectSnapshotNow(btn, hooks = {}) {
  await withBtn(btn, "采集中...", async () => {
    try {
      const d = await api("/api/monitor/collect", { method: "POST" });
      hooks.applyBatteryUI?.(d.battery);
      hooks.applyStatsUI?.(d.stats);
      loadSnapshots();
      loadHealthMetrics();
      showToast("实时体征采样已保存", "ok");
    } catch (e) {
      showToast("采集失败: " + e.message, "err");
    }
  });
}

export function stressLevelLabel(v) {
  if (v == null) return "暂无记录";
  if (v <= 29) return "轻松";
  if (v <= 59) return "正常";
  if (v <= 79) return "中等";
  return "偏高";
}

export function applyHealthOverviewUI(ov) {
  if (!ov) return;
  state.healthMetrics = ov;
  const lat = ov.latest || {};
  const sl = ov.latest_sleep || null;

  if (lat.heart_rate_bpm != null) {
    const curHr = document.getElementById("m-hr").textContent;
    if (!curHr || curHr === "--") document.getElementById("m-hr").textContent = String(lat.heart_rate_bpm);
  }
  document.getElementById("m-spo2").textContent = lat.spo2_percent != null ? `${lat.spo2_percent}%` : "--";
  document.getElementById("m-stress").textContent = lat.stress_score != null ? `${lat.stress_score}` : "--";
  document.getElementById("m-sleep").textContent = sl ? fmtDurMin(sl.total_minutes) : "--";

  document.getElementById("bio-spo2-val").textContent = lat.spo2_percent != null ? `${lat.spo2_percent}%` : "--%";
  document.getElementById("bio-spo2-at").textContent = lat.spo2_at ? `记录于 ${lat.spo2_at.slice(5, 16)}` : "未开启或暂无血氧记录";

  document.getElementById("bio-stress-val").textContent = lat.stress_score != null ? `${lat.stress_score} · ${stressLevelLabel(lat.stress_score)}` : "--";
  document.getElementById("bio-stress-at").textContent = lat.stress_at ? `记录于 ${lat.stress_at.slice(5, 16)}` : "未开启或暂无压力记录";

  if (sl) {
    const rrTxt = sl.avg_respiratory_rate != null ? ` · 呼吸 ${sl.avg_respiratory_rate}/分` : "";
    document.getElementById("bio-sleep-val").textContent = `${fmtDurMin(sl.total_minutes)}${rrTxt}`;
    const spTxt = sl.avg_spo2 != null ? ` · 夜间血氧 ${sl.avg_spo2}%` : "";
    const qTxt = sl.sleep_quality != null ? ` · 评分 ${sl.sleep_quality}` : "";
    document.getElementById("bio-sleep-meta").textContent = `${(sl.bed_at || "").slice(5, 16)} → ${(sl.wakeup_at || "").slice(11, 16)}${qTxt}${spTxt}`;

    const deep = sl.deep_minutes || 0, light = sl.light_minutes || 0, rem = sl.rem_minutes || 0, awake = sl.awake_minutes || 0;
    const tot = Math.max(1, deep + light + rem + awake);
    const sessionsHtml = (ov.sleep_sessions || []).slice(0, 4).map((x) => `
      <div class="chip">${escapeHtml((x.bed_at || "").slice(5, 10))} · 总 ${fmtDurMin(x.total_minutes)} (深${x.deep_minutes}m / 浅${x.light_minutes}m / REM${x.rem_minutes}m)</div>
    `).join("");
    document.getElementById("bio-sleep-detail").innerHTML = `
      <div class="row" style="justify-content: space-between; font-size: 12px; color: var(--text-2);">
        <span>深睡 ${deep}m · 浅睡 ${light}m · REM ${rem}m · 清醒 ${awake}m</span>
      </div>
      <div style="height: 10px; border-radius: 99px; background: rgba(255,255,255,0.06); overflow: hidden; display: flex;">
        <div style="width: ${(deep / tot) * 100}%; background: #4f46e5;" title="深睡"></div>
        <div style="width: ${(light / tot) * 100}%; background: #38bdf8;" title="浅睡"></div>
        <div style="width: ${(rem / tot) * 100}%; background: #a855f7;" title="REM"></div>
        <div style="width: ${(awake / tot) * 100}%; background: #f59e0b;" title="清醒"></div>
      </div>
      ${sessionsHtml ? `<div class="row" style="flex-wrap: wrap; gap: 6px; margin-top: 2px;">${sessionsHtml}</div>` : ""}
    `;
  } else {
    document.getElementById("bio-sleep-val").textContent = "--";
    document.getElementById("bio-sleep-meta").textContent = "暂无睡眠记录（佩戴入睡后可点「同步体征文件」获取）";
    document.getElementById("bio-sleep-detail").innerHTML = "";
  }
  renderSparkline();
}

export async function loadHealthMetrics() {
  try {
    const d = await api("/api/health/metrics?days=7&limit=200");
    applyHealthOverviewUI(d);
  } catch (_) {}
}

export async function syncHealthFilesNow(btn = null, onLogs) {
  await withBtn(btn, "同步体征中...", async () => {
    try {
      const d = await api("/api/band/health/sync?include_past=true&max_files=24", { method: "POST" });
      if (d.overview) applyHealthOverviewUI(d.overview);
      const s = d.sync || {};
      showToast(
        `体征文件同步完成：${s.files_fetched ?? 0} 个文件（日常 ${s.daily_count ?? 0} · 手动 ${s.manual_count ?? 0} · 睡眠 ${s.sleep_count ?? 0}）`,
        "ok",
      );
      onLogs?.();
    } catch (e) {
      showToast("体征文件同步失败: " + e.message, "err");
    }
  });
}

export async function loadSnapshots() {
  try {
    const d = await api("/api/monitor/snapshots?limit=24");
    state.snapshots = d.snapshots || [];
    renderSparkline();
    document.getElementById("snapshots-strip").innerHTML = state.snapshots.slice(0, 6).map((s) => `
      <div class="chip">${escapeHtml((s.created_at || "").slice(11, 16))} · ${s.battery_percent ?? "-"}% · 步${s.steps ?? "-"} · 心${s.heart_rate_bpm ?? "-"}</div>`).join("");
  } catch (_) {}
}
