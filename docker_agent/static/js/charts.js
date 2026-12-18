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
