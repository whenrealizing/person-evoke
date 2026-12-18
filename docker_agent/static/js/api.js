export function showToast(msg, type = "ok") {
  const el = document.getElementById("toast");
  if (!el) return;
  el.textContent = msg;
  el.className = "toast " + type;
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), 4000);
}

export async function withBtn(btn, loadingText, fn) {
  const orig = btn ? btn.textContent : "";
  if (btn) {
    btn.disabled = true;
    if (loadingText) btn.textContent = loadingText;
  }
  try {
    return await fn();
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = orig;
    }
  }
}

export async function api(url, opts = {}) {
  const res = await fetch(url, { headers: { "Content-Type": "application/json" }, ...opts });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

export async function ingest(kind, fields = {}) {
  const result = await api("/api/ingest", {
    method: "POST",
    body: JSON.stringify({ ...fields, kind }),
  });
  return result.data;
}

export function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

export function toDatetimeLocalVal(s) {
  return s ? s.trim().replace(" ", "T").slice(0, 16) : "";
}

export function todayDateStr() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

export function fmtMins(m) {
  const num = Number(m || 0);
  if (num >= 60) {
    const h = Math.floor(num / 60);
    const rem = Math.round(num % 60);
    return rem > 0 ? `${h}h ${rem}m` : `${h}h`;
  }
  return `${Math.round(num * 10) / 10}m`;
}

export function fmtDurMin(m) {
  if (m == null || isNaN(m)) return "--";
  const h = Math.floor(Number(m) / 60);
  const mm = Math.round(Number(m) % 60);
  return h > 0 ? `${h}h${mm}m` : `${mm}m`;
}

export function fmtCountdown(sec) {
  const s0 = Math.max(0, Math.floor(sec));
  const m = Math.floor(s0 / 60);
  const s = s0 % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function fmtMinutesCountdown(mins) {
  const m = Math.max(0, Math.round(mins));
  if (m < 60) return `${m}分钟`;
  const h = Math.floor(m / 60);
  const r = m % 60;
  return r ? `${h}小时${r}分` : `${h}小时`;
}

export function parseHhMmToMin(ts) {
  if (!ts || ts.length < 16) return 0;
  const hh = parseInt(ts.slice(11, 13), 10) || 0;
  const mm = parseInt(ts.slice(14, 16), 10) || 0;
  const ss = parseInt(ts.slice(17, 19), 10) || 0;
  return hh * 60 + mm + ss / 60;
}

export function toMins(hhmm) {
  const [h, m] = (hhmm || "00:00").split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}

export function parseTimeMin(hhmm) {
  const m = String(hhmm || "").match(/^(\d{1,2}):(\d{1,2})/);
  if (!m) return null;
  return Number(m[1]) * 60 + Number(m[2]);
}

export function openModal(id) {
  document.getElementById(id)?.classList.remove("hidden");
}

export function closeModal(id) {
  document.getElementById(id)?.classList.add("hidden");
}

export function backdropClose(ev, id) {
  if (ev.target.id === id) closeModal(id);
}
