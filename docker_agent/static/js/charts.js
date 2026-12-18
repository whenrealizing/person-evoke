import { escapeHtml } from "./api.js";
import { state } from "./store.js";

const COLOR_MAP = {
  battery_percent: "#10b981",
  steps: "#f59e0b",
  heart_rate_bpm: "#f43f5e",
  spo2: "#22d3ee",
  stress: "#a78bfa",
};

const LABEL_MAP = {
  battery_percent: "电量 (%)",
  steps: "步数",
  heart_rate_bpm: "心率 (bpm)",
  spo2: "血氧 (%)",
  stress: "压力",
};

function _collectSeriesPoints() {
  if (state.chartMetric === "spo2") {
    return ((state.healthMetrics && state.healthMetrics.spo2_series) || []).map((p) => ({
      t: (p.recorded_at || "").slice(5, 16),
      v: p.value,
    }));
  }
  if (state.chartMetric === "stress") {
    return ((state.healthMetrics && state.healthMetrics.stress_series) || []).map((p) => ({
      t: (p.recorded_at || "").slice(5, 16),
      v: p.value,
    }));
  }
  if (state.chartMetric === "heart_rate_bpm") {
    const hm = ((state.healthMetrics && state.healthMetrics.hr_series) || []).map((p) => ({
      t: (p.recorded_at || "").slice(5, 16),
      v: p.value,
    }));
    const sn = [...state.snapshots]
      .reverse()
      .map((s) => ({ t: (s.created_at || "").slice(5, 16), v: s.heart_rate_bpm }))
      .filter((p) => p.v !== null && p.v !== undefined);
    return hm.length >= sn.length ? hm : sn;
  }
  return [...state.snapshots]
    .reverse()
    .map((s) => ({ t: (s.created_at || "").slice(11, 16), v: s[state.chartMetric] }))
    .filter((p) => p.v !== null && p.v !== undefined);
}

export function renderSparkline() {
  const box = document.getElementById("spark-box");
  if (!box) return;
  const pts = _collectSeriesPoints();
  if (!pts.length) {
    if (state.chartInstance) {
      state.chartInstance.destroy();
      state.chartInstance = null;
    }
    box.innerHTML = `<div class="empty-state" style="padding:28px;border:0;">暂无体征历史数据</div>`;
    return;
  }

  const vals = pts.map((p) => Number(p.v));
  const min = Math.min(...vals);
  const max = Math.max(...vals);
  const last = vals[vals.length - 1];
  const color = COLOR_MAP[state.chartMetric] || "#10b981";

  if (typeof window.Chart === "function") {
    if (state.chartInstance) {
      state.chartInstance.destroy();
      state.chartInstance = null;
    }
    box.innerHTML = `
      <div style="position:relative;width:100%;height:100%;">
        <div style="position:absolute;top:2px;right:8px;font-size:11px;color:var(--muted);z-index:2;pointer-events:none;">最新 ${escapeHtml(last)} · 范围 ${escapeHtml(min)}~${escapeHtml(max)} (${pts.length}点)</div>
        <canvas id="spark-canvas" style="width:100%;height:100%;display:block;"></canvas>
      </div>`;
    const canvas = document.getElementById("spark-canvas");
    const ctx = canvas.getContext("2d");
    const grad = ctx.createLinearGradient(0, 0, 0, 108);
    grad.addColorStop(0, `${color}44`);
    grad.addColorStop(1, `${color}02`);

    state.chartInstance = new window.Chart(ctx, {
      type: "line",
      data: {
        labels: pts.map((p) => p.t),
        datasets: [
          {
            label: LABEL_MAP[state.chartMetric] || state.chartMetric,
            data: vals,
            borderColor: color,
            backgroundColor: grad,
            borderWidth: 2,
            fill: true,
            tension: 0.32,
            pointRadius: pts.length > 40 ? 0 : 2.5,
            pointHoverRadius: 4.5,
            pointBackgroundColor: color,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: { duration: 220 },
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: "rgba(13, 19, 33, 0.95)",
            borderColor: "rgba(255,255,255,0.14)",
            borderWidth: 1,
            titleColor: "#94a3b8",
            bodyColor: "#f1f5f9",
            padding: 8,
            displayColors: false,
          },
        },
        scales: {
          x: {
            grid: { display: false },
            ticks: { color: "#7e8da6", maxTicksLimit: 6, font: { size: 10 } },
          },
          y: {
            grid: { color: "rgba(255,255,255,0.05)" },
            ticks: { color: "#7e8da6", maxTicksLimit: 4, font: { size: 10 } },
          },
        },
      },
    });
    return;
  }

  // Fallback SVG if Chart.js is not loaded
  const w = 620;
  const h = 105;
  const pad = 12;
  const span = Math.max(1, max - min);
  const coords = pts.map((p, i) => [
    pts.length === 1 ? w / 2 : pad + (i / (pts.length - 1)) * (w - pad * 2),
    h - pad - ((Number(p.v) - min) / span) * (h - pad * 2),
  ]);
  const poly = coords.map((c) => c.join(",")).join(" ");
  box.innerHTML = `<div style="position:relative;width:100%;height:100%;"><div style="position:absolute;top:4px;right:8px;font-size:11px;color:var(--muted);">最新 ${last} · 范围 ${min}~${max} (${pts.length}点)</div><svg viewBox="0 0 ${w} ${h}" width="100%" height="100%" preserveAspectRatio="none"><polyline fill="none" stroke="${color}" stroke-width="2.5" points="${poly}" />${coords.map(([x, y]) => `<circle cx="${x}" cy="${y}" r="2.8" fill="${color}" />`).join("")}</svg></div>`;
}

export function renderSleepFocusChart(series) {
  const box = document.getElementById("sleep-focus-chart-box");
  if (!box) return;
  const rows = Array.isArray(series) ? series : [];
  if (!rows.length) {
    if (state.sleepFocusChart) {
      state.sleepFocusChart.destroy();
      state.sleepFocusChart = null;
    }
    box.innerHTML = `<div class="empty-state" style="padding:28px;border:0;">暂无睡眠与专注对照数据</div>`;
    return;
  }

  const labels = rows.map((r) => (r.date || "").slice(5));
  const sleepHrs = rows.map((r) => (r.sleep_minutes != null ? Number((r.sleep_minutes / 60).toFixed(1)) : null));
  const focusMins = rows.map((r) => r.screen_minutes ? Number((r.study_minutes + r.build_minutes).toFixed(1)) : null);
  const focusRatio = rows.map((r) => (r.foreground_share_percent != null ? Number(r.foreground_share_percent) : null));

  if (typeof window.Chart === "function") {
    if (state.sleepFocusChart) {
      state.sleepFocusChart.destroy();
      state.sleepFocusChart = null;
    }
    box.innerHTML = `<canvas id="sleep-focus-canvas" style="width:100%;height:100%;display:block;"></canvas>`;
    const ctx = document.getElementById("sleep-focus-canvas").getContext("2d");
    state.sleepFocusChart = new window.Chart(ctx, {
      data: {
        labels,
        datasets: [
          {
            type: "bar",
            label: "睡眠时长 (h)",
            data: sleepHrs,
            yAxisID: "ySleep",
            backgroundColor: "rgba(129, 140, 248, 0.42)",
            borderColor: "#818cf8",
            borderWidth: 1,
            borderRadius: 6,
          },
          {
            type: "line",
            label: "学习与创作 (min)",
            data: focusMins,
            yAxisID: "yFocus",
            borderColor: "#30d158",
            backgroundColor: "rgba(48, 209, 88, 0.14)",
            borderWidth: 2.5,
            tension: 0.3,
            pointRadius: 3.5,
          },
          {
            type: "line",
            label: "学习与创作占比 (%)",
            data: focusRatio,
            yAxisID: "yRatio",
            borderColor: "#38bdf8",
            borderDash: [4, 4],
            borderWidth: 1.8,
            tension: 0.3,
            pointRadius: 2.5,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { labels: { color: "#cbd5e1", font: { size: 11 } } },
          tooltip: {
            backgroundColor: "rgba(10, 14, 24, 0.96)",
            borderColor: "rgba(255,255,255,0.14)",
            borderWidth: 1,
          },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: "#868e9e", font: { size: 11 } } },
          ySleep: {
            position: "left",
            min: 0,
            max: 12,
            grid: { color: "rgba(255,255,255,0.05)" },
            ticks: { color: "#a5b4fc", font: { size: 10 }, callback: (v) => `${v}h` },
          },
          yFocus: {
            position: "right",
            min: 0,
            grid: { display: false },
            ticks: { color: "#4ade80", font: { size: 10 }, callback: (v) => `${v}m` },
          },
          yRatio: { display: false, min: 0, max: 105 },
        },
      },
    });
    return;
  }

  box.innerHTML = `<div class="row" style="flex-wrap:wrap;gap:8px;">${rows.map((r, i) => `
    <div class="stat-mini" style="min-width:110px;">
      <div class="lbl">${escapeHtml((r.date || "").slice(5))}</div>
      <div class="val" style="font-size:14px;">睡 ${r.sleep_minutes != null ? (r.sleep_minutes / 60).toFixed(1) + "h" : "--"} · 投入 ${focusMins[i] == null ? "—" : Math.round(focusMins[i]) + "m"}</div>
    </div>`).join("")}</div>`;
}

export function renderWorkoutTrendChart(dailySeries) {
  const box = document.getElementById("workout-trend-chart-box");
  if (!box) return;
  const rows = Array.isArray(dailySeries) ? dailySeries : [];
  if (!rows.length) {
    if (state.workoutChart) {
      state.workoutChart.destroy();
      state.workoutChart = null;
    }
    box.innerHTML = `<div class="empty-state" style="padding:28px;border:0;">暂无近 7 天运动趋势数据</div>`;
    return;
  }

  const labels = rows.map((r) => (r.date || "").slice(5));
  const steps = rows.map((r) => Number(r.steps || 0));
  const cals = rows.map((r) => Number(r.calories || 0));

  if (typeof window.Chart === "function") {
    if (state.workoutChart) {
      state.workoutChart.destroy();
      state.workoutChart = null;
    }
    box.innerHTML = `<canvas id="workout-trend-canvas" style="width:100%;height:100%;display:block;"></canvas>`;
    const ctx = document.getElementById("workout-trend-canvas").getContext("2d");
    state.workoutChart = new window.Chart(ctx, {
      data: {
        labels,
        datasets: [
          {
            type: "bar",
            label: "步数",
            data: steps,
            yAxisID: "ySteps",
            backgroundColor: "rgba(245, 158, 11, 0.45)",
            borderColor: "#f59e0b",
            borderWidth: 1,
            borderRadius: 7,
          },
          {
            type: "line",
            label: "活动热量 (kcal)",
            data: cals,
            yAxisID: "yCal",
            borderColor: "#f43f5e",
            backgroundColor: "rgba(244, 63, 94, 0.14)",
            borderWidth: 2.2,
            tension: 0.3,
            pointRadius: 3.5,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { labels: { color: "#cbd5e1", font: { size: 11 } } },
          tooltip: {
            backgroundColor: "rgba(10, 14, 24, 0.96)",
            borderColor: "rgba(255,255,255,0.14)",
            borderWidth: 1,
          },
        },
        scales: {
          x: { grid: { display: false }, ticks: { color: "#868e9e", font: { size: 11 } } },
          ySteps: {
            position: "left",
            min: 0,
            grid: { color: "rgba(255,255,255,0.05)" },
            ticks: { color: "#fbbf24", font: { size: 10 } },
          },
          yCal: {
            position: "right",
            min: 0,
            grid: { display: false },
            ticks: { color: "#fb7185", font: { size: 10 }, callback: (v) => `${v}k` },
          },
        },
      },
    });
    return;
  }

  box.innerHTML = `<div class="row" style="flex-wrap:wrap;gap:8px;">${rows.map((r, i) => `
    <div class="stat-mini" style="min-width:100px;">
      <div class="lbl">${escapeHtml((r.date || "").slice(5))}</div>
      <div class="val" style="font-size:14px;">${r.steps || 0} 步 · ${r.calories || 0} kcal</div>
    </div>`).join("")}</div>`;
}

export function renderRhythmCompareCanvas(data) {
  const box = document.getElementById("rhythm-canvas-body");
  const readout = document.getElementById("rhythm-hover-readout");
  if (!box) return;
  const hours = (data && data.hours) || [];
  if (!hours.length) {
    box.innerHTML = `<div class="empty-state" style="padding:28px;border:0;">暂无当日同步节律数据</div>`;
    return;
  }

  const W = 920;
  const leftPad = 78;
  const rightPad = 18;
  const plotW = W - leftPad - rightPad;
  const colW = plotW / 24;

  // 3 aligned horizontal bands
  const t1Top = 18, t1H = 74;  // Track 1: Sleep + Heart Rate + Stress
  const t2Top = 108, t2H = 44; // Track 2: Movement (Steps)
  const t3Top = 168, t3H = 56; // Track 3: Focus vs Distraction
  const H = 246;

  const hrVals = hours.map((x) => x.avg_hr).filter((v) => v != null);
  const hrMin = hrVals.length ? Math.max(40, Math.min(...hrVals) - 8) : 50;
  const hrMax = hrVals.length ? Math.min(180, Math.max(...hrVals) + 8) : 120;
  const maxSteps = Math.max(300, ...hours.map((x) => Number(x.steps || 0)));

  const xCenter = (h) => leftPad + (h + 0.5) * colW;
  const xLeft = (h) => leftPad + h * colW;

  // Grid lines every 3 hours
  const gridTicks = [0, 3, 6, 9, 12, 15, 18, 21, 24];
  const gridSvg = gridTicks.map((h) => {
    const x = leftPad + h * colW;
    return `
      <line x1="${x.toFixed(1)}" y1="${t1Top}" x2="${x.toFixed(1)}" y2="${t3Top + t3H}" stroke="rgba(255,255,255,0.06)" stroke-dasharray="${h % 6 === 0 ? "" : "3,3"}" />
      ${h < 24 ? `<text x="${x.toFixed(1)}" y="${H - 6}" fill="#7e8da6" font-size="10" text-anchor="middle">${String(h).padStart(2, "0")}:00</text>` : ""}`;
  }).join("");

  // Sleep background bands across all tracks
  const sleepSvg = hours.map((x) => {
    if (!x.sleep_min || x.sleep_min <= 0) return "";
    const op = Math.min(0.28, 0.08 + (x.sleep_min / 60) * 0.2);
    return `<rect x="${xLeft(x.hour).toFixed(1)}" y="${t1Top}" width="${colW.toFixed(1)}" height="${t1H}" fill="rgba(129, 140, 248, ${op.toFixed(2)})" />`;
  }).join("");

  // Track 1: HR polyline & Stress polyline
  const hrPts = [];
  const stPts = [];
  for (const x of hours) {
    if (x.avg_hr != null) {
      const y = t1Top + t1H - 6 - ((x.avg_hr - hrMin) / Math.max(1, hrMax - hrMin)) * (t1H - 14);
      hrPts.push([xCenter(x.hour), y, x.avg_hr]);
    }
    if (x.avg_stress != null) {
      const y = t1Top + t1H - 6 - (Math.min(100, x.avg_stress) / 100) * (t1H - 14);
      stPts.push([xCenter(x.hour), y, x.avg_stress]);
    }
  }
  const hrLine = hrPts.length >= 2
    ? `<polyline fill="none" stroke="#f43f5e" stroke-width="2.2" stroke-linejoin="round" points="${hrPts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ")}" />`
    : "";
  const hrDots = hrPts.map((p) => `<circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="2.6" fill="#f43f5e" />`).join("");
  const stLine = stPts.length >= 2
    ? `<polyline fill="none" stroke="#a78bfa" stroke-width="1.6" stroke-dasharray="4,3" points="${stPts.map((p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`).join(" ")}" />`
    : "";

  // Track 2: Movement steps bars
  const stepBars = hours.map((x) => {
    const s = Number(x.steps || 0);
    if (s <= 0) return "";
    const bh = Math.max(3, (s / maxSteps) * (t2H - 8));
    const bx = xLeft(x.hour) + 5;
    const bw = Math.max(4, colW - 10);
    return `<rect x="${bx.toFixed(1)}" y="${(t2Top + t2H - bh).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="3" fill="rgba(245, 158, 11, 0.78)" />`;
  }).join("");

  // Track 3: Stacked Focus (green) + Neutral (slate) + Distraction (red) bars
  const focusBars = hours.map((x) => {
    const fm = Number(x.focus_min || 0);
    const nm = Number(x.neutral_min || 0);
    const dm = Number(x.distraction_min || 0);
    const tot = fm + nm + dm;
    if (tot <= 0.1) return "";
    const scale = (t3H - 6) / 60;
    const bx = xLeft(x.hour) + 4;
    const bw = Math.max(5, colW - 8);
    let curY = t3Top + t3H;
    let out = "";
    const segs = [
      [fm, "#10b981"],
      [nm, "#475569"],
      [dm, "#f43f5e"],
    ];
    for (const [m, color] of segs) {
      if (m <= 0.1) continue;
      const sh = Math.min(curY - t3Top, Math.max(2, m * scale));
      curY -= sh;
      out += `<rect x="${bx.toFixed(1)}" y="${curY.toFixed(1)}" width="${bw.toFixed(1)}" height="${sh.toFixed(1)}" rx="2" fill="${color}" />`;
    }
    return out;
  }).join("");

  // Interactive hover columns
  const hitCols = hours.map((x) => `
    <rect class="rhythm-hit" data-hour="${x.hour}" x="${xLeft(x.hour).toFixed(1)}" y="${t1Top}" width="${colW.toFixed(1)}" height="${t3Top + t3H - t1Top}" fill="transparent" style="cursor:crosshair;" />
  `).join("");

  box.innerHTML = `
    <svg id="rhythm-svg" viewBox="0 0 ${W} ${H}" width="100%" style="min-width:680px;display:block;">
      <rect x="${leftPad}" y="${t1Top}" width="${plotW}" height="${t1H}" rx="8" fill="rgba(255,255,255,0.02)" stroke="rgba(255,255,255,0.06)" />
      <rect x="${leftPad}" y="${t2Top}" width="${plotW}" height="${t2H}" rx="8" fill="rgba(255,255,255,0.02)" stroke="rgba(255,255,255,0.06)" />
      <rect x="${leftPad}" y="${t3Top}" width="${plotW}" height="${t3H}" rx="8" fill="rgba(255,255,255,0.02)" stroke="rgba(255,255,255,0.06)" />

      <text x="10" y="${t1Top + 26}" fill="#cbd5e1" font-size="11" font-weight="700">生理体征</text>
      <text x="10" y="${t1Top + 42}" fill="#7e8da6" font-size="9.5">心率·压力·睡眠</text>

      <text x="10" y="${t2Top + 20}" fill="#fbbf24" font-size="11" font-weight="700">运动活跃</text>
      <text x="10" y="${t2Top + 34}" fill="#7e8da6" font-size="9.5">小时步数</text>

      <text x="10" y="${t3Top + 24}" fill="#34d399" font-size="11" font-weight="700">屏幕专注</text>
      <text x="10" y="${t3Top + 38}" fill="#7e8da6" font-size="9.5">专注·分心</text>

      ${gridSvg}
      ${sleepSvg}
      ${stLine}
      ${hrLine}
      ${hrDots}
      ${stepBars}
      ${focusBars}
      <line id="rhythm-crosshair" x1="-10" y1="${t1Top}" x2="-10" y2="${t3Top + t3H}" stroke="#fbbf24" stroke-width="1.4" stroke-dasharray="3,2" opacity="0" pointer-events="none" />
      ${hitCols}
    </svg>`;

  const cross = document.getElementById("rhythm-crosshair");
  const svg = document.getElementById("rhythm-svg");
  if (svg && readout) {
    svg.querySelectorAll(".rhythm-hit").forEach((rect) => {
      rect.addEventListener("mouseenter", () => {
        const h = Number(rect.dataset.hour);
        const row = hours[h];
        if (!row) return;
        const cx = xCenter(h);
        if (cross) {
          cross.setAttribute("x1", cx.toFixed(1));
          cross.setAttribute("x2", cx.toFixed(1));
          cross.setAttribute("opacity", "0.9");
        }
        readout.innerHTML = `
          <span><strong style="color:#fbbf24;">${String(h).padStart(2, "0")}:00 - ${String((h + 1) % 24).padStart(2, "0")}:00</strong></span>
          <span>心率 <strong style="color:#fb7185;">${row.avg_hr != null ? row.avg_hr + " bpm" : "--"}</strong></span>
          <span>压力 <strong style="color:#a78bfa;">${row.avg_stress != null ? row.avg_stress : "--"}</strong></span>
          <span>步数 <strong style="color:#fbbf24;">${row.steps || 0}</strong></span>
          <span>专注 <strong style="color:#34d399;">${row.focus_min || 0}m</strong> · 分心 <strong style="color:#fb7185;">${row.distraction_min || 0}m</strong></span>
          ${row.top_app ? `<span class="chip">${escapeHtml(row.top_app)}</span>` : ""}
        `;
      });
    });
    svg.addEventListener("mouseleave", () => {
      if (cross) cross.setAttribute("opacity", "0");
    });
  }
}
