import { appList, icon, rhythm, summary } from "./overviewVisuals.js";
import { bindExperiments, elapsed, experimentsView, patternView } from "./focusPatterns.js";
import { api, escapeHtml as esc, todayDateStr } from "../api.js";

const el = id => document.getElementById("ov-" + id);
const duration = m => {
  if (m == null) return "—";
  const n = Math.round(m);
  if (m > 0 && !n) return "<1 分钟";
  return n < 60 ? n + " 分钟" : Math.floor(n / 60) + " 小时 " + n % 60 + " 分";
};
const clock = s => s?.slice(11, 16) || "—";
function coachPanel(d, today) {
  const review=d.review;
  const fromAgent=review?.source==="ai_mcp";
  const tips=fromAgent ? (review.suggestions || []).filter(Boolean) : [];
  const message=tips[0] || review?.summary_md || (d.reviewError ? "复盘读取失败，请刷新重试。" : "这一天还没有复盘，先查看下方的活动轨迹。");
  const active=Object.values(d.experiments || {}).filter(r=>r.status==="active").length;
  return `<section class="coach-panel">
    <div class="ov-heading"><h2>${icon("bolt")} 改善建议 · 效果追踪</h2>
    <small>${fromAgent ? "Agent 复盘 · "+clock(review.updated_at) : "复盘记录"}</small></div>
    <p>${esc(message)}</p>
    ${active ? `<div class="coach-active">${Object.entries(d.experiments).filter(([,r])=>r.status==="active").map(([k,r])=>
       `<span>${k==="longest"?"连续专注":"睡前社交"} · 已记录 ${r.after.days} 天 · ${r.delta==null?"等待有效样本":(r.delta>0?"增加 ":r.delta<0?"减少 ":"持平 ")+elapsed(Math.abs(r.delta))}</span>`).join("")}</div>`:""}
    ${tips.length>1 ? `<details><summary>其余 ${tips.length-1} 条建议</summary><ul>${tips.slice(1).map(t=>`<li>${esc(t)}</li>`).join("")}</ul></details>` : ""}
    ${today ? `<details id="ov-tracking" ${trackingOpen?"open":""}><summary>${active?active+" 项追踪中":"选择 7 天追踪"} ${icon("arrow")}</summary>${experimentsView(d.experiments)}</details>` : ""}
    </section>`;
}

function windowsView(w) {
  if (!w.before) return "<p>暂无主睡眠记录，无法定位睡前和醒后时段。</p>";
  return '<div class="ov-pair">'+[["moon","睡前一小时", w.before], ["sun",w.after_complete ? "醒后首小时" : "醒后首小时 · 进行中", w.after]]
    .map(([symbol,label,part])=>`<div class="ov-window"><div class="ov-heading"><h3>${icon(symbol)}${label}</h3><strong>${part.screen_minutes ? duration(part.screen_minutes) : "—"}</strong></div>
      ${appList(part.activities,3,true)}</div>`).join("")+"</div>" +
    (w.overlap_minutes ? `<p class="ov-note">睡眠与屏幕记录重叠 ${duration(w.overlap_minutes)}，设备时间可能存在偏差。</p>` : "");
}

function historyRows(series) {
  const rows = series.slice().reverse();
  const hasData = r=>r.screen_minutes || r.sleep_minutes != null;
  const row = r=>`<button class="ov-history" data-date="${r.date}"><span>${r.date.slice(5)}</span><span>${r.sleep_minutes == null ? "—" : (r.sleep_minutes/60).toFixed(1)+"h"}</span><span>${r.screen_minutes ? Math.round(r.longest_seconds/60)+"m" : "—"}</span><span>${r.screen_minutes ? Math.round(r.distraction_minutes)+"m" : "—"}</span><span>${r.foreground_share_percent == null ? "—" : r.foreground_share_percent+"%"}</span></button>`;
  const missing = rows.filter(r=>!hasData(r));
  return rows.filter(hasData).map(row).join("") + (missing.length
    ? `<details><summary>${missing.length} 天没有屏幕或睡眠记录</summary>${missing.map(row).join("")}</details>` : "");
}

function render(d) {
  const root = el("content"), s = d.screen;
  const observed = d.series.filter(r => r.screen_minutes > 0);
  const paired = observed.filter(r => r.sleep_minutes != null);
  const peak = d.hours.reduce((a,b) => b.focus_min > a.focus_min ? b : a);
  const today = d.date === todayDateStr();
  root.innerHTML = `<section class="ov-summary">
    ${summary(d)}
    ${s.classified_percent == null ? "" : `<p class="ov-coverage">前台时长中，${s.classified_percent}% 可归入学习、创作或分心类。用途未定 ${duration(s.neutral_minutes)}，多类并行 ${duration(s.mixed_minutes)}。应用类别无法说明你当时有多专心。</p>`}
    ${coachPanel(d,today)}
    </section>
    <div class="ov-main">
      <section class="card ov-rhythm">${rhythm(d.hours)}</section>
      <section class="card ov-apps"><div class="ov-heading"><h2>时间去向</h2><small>按使用时长</small></div>
      ${appList(s.activities)}
      </section>
    </div>
    <div class="ov-pages" role="group" aria-label="分析详情">
      ${[["windows","睡前与醒后"],["patterns","专注分析"],["history","历史对照"]].map(([key,label])=>`<button data-view="${key}">${label}</button>`).join("")}
    </div>
    <section class="card" data-page="windows">${windowsView(d.windows)}</section>
    <div data-page="patterns">${patternView(d)}</div>
    <div data-page="history">
    <section class="card"><div class="ov-heading"><h2>每日对照</h2><div class="seg-group">${[7,30].map(n=>`<button class="seg-btn ${days===n?"active amber":""}" data-days="${n}">近 ${n} 天</button>`).join("")}</div></div>
    <p>屏幕有记录 ${observed.length} 天 · 睡眠与屏幕都有记录 ${paired.length} 天${paired.length < 7 ? "，暂不判断长期规律" : ""}</p>
    <div class="ov-history"><b>日期</b><b>睡眠</b><b>最长连续</b><b>分心类</b><b>专注类占比</b></div>
    ${historyRows(d.series)}</section></div>
    <details class="ov-method"><summary>数据来源与统计方式</summary>
    <p>学习与创作类 ${duration(s.focus_minutes)} · 分心类 ${duration(s.distraction_minutes)} · 并行 ${duration(s.mixed_minutes)} · 手动计时另计 ${duration(d.series.at(-1).core_focus_minutes)}</p>
    <p>学习与创作占比以全部前台时长为分母，包括用途未定和并行时段。多端重叠只计一次。条形长度表示各项占该时段屏幕使用的比例。应用名称来自前台记录，无法确定具体用途。</p></details>`;
  function switchView(key) {
    view = key;
    root.querySelectorAll("[data-view]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.view===key)));
    root.querySelectorAll("[data-page]").forEach(p=>p.hidden=p.dataset.page!==key);
  }
  root.querySelectorAll("[data-view]").forEach(b=>b.onclick=()=>switchView(b.dataset.view));
  switchView(view);
  function selectHour(index) {
    const h = d.hours[index];
    root.querySelectorAll("[data-hour]").forEach(btn=>btn.setAttribute("aria-pressed", String(+btn.dataset.hour === index)));
    const facts = [];
    if (h.sleep_min) facts.push("睡眠 "+duration(h.sleep_min));
    if (h.avg_hr) facts.push("心率 "+h.avg_hr+" bpm");
    if (h.steps) facts.push(h.steps+" 步");
    const apps=h.activities.map(a=>esc(a.label)+" "+elapsed(a.seconds));
    el("detail").innerHTML = `<div class="ov-heading"><b>${h.label} – ${String((h.hour+1)%24).padStart(2,"0")}:00</b><small>${facts.join(" · ")}</small></div>
      <div class="ov-current">${apps.slice(0,2).join("　") || (facts.length ? "暂无屏幕使用记录" : "暂无记录")}</div>
      ${apps.length>2?`<details><summary>另有 ${apps.length-2} 项</summary>${apps.slice(2).join("<br>")}</details>`:""}`;
  }
  root.querySelectorAll("[data-hour]").forEach(btn=>{
    btn.onclick=()=>selectHour(+btn.dataset.hour);
    btn.onkeydown=e=>{
      if (!["ArrowLeft","ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      const hour=(+btn.dataset.hour+(e.key==="ArrowRight"?1:23))%24;
      root.querySelector("[data-hour='"+hour+"']").focus();
      selectHour(hour);
    };
  });
  root.querySelectorAll("[data-days]").forEach(btn=>btn.onclick=async()=>{
    days=+btn.dataset.days;
    await loadOverview();
    el("content").querySelector(".ov-pages")?.scrollIntoView({block:"start"});
  });
  root.querySelectorAll("[data-date]").forEach(btn=>btn.onclick=()=>{el("date").value=btn.dataset.date; view="windows"; loadOverview(); el("date").scrollIntoView({block:"center"});});
  const tracking=el("tracking");
  if (tracking) tracking.ontoggle=()=>{trackingOpen=tracking.open;};
  bindExperiments(root, loadOverview);
  const latest = [...d.hours].reverse().find(h => h.activities.length);
  selectHour(today || !peak.focus_min ? (latest?.hour ?? d.hours.find(h => h.sleep_min || h.steps)?.hour ?? 0) : peak.hour);
}

let days = 7, request = 0, view = "windows", trackingOpen=false;
export async function loadOverview() {
  const input = el("date"), today = todayDateStr(), id = ++request;
  input.max = today;
  if (!input.value || input.value > today) input.value = today;
  const date = input.value;
  input.onchange = () => loadOverview();
  el("today").onclick = () => { input.value = todayDateStr(); loadOverview(); };
  el("refresh").innerHTML=icon("refresh");
  el("refresh").setAttribute("aria-label","刷新数据");
  el("refresh").title="刷新数据";
  el("refresh").onclick = () => loadOverview();
  el("prev").onclick = () => { input.stepDown(); loadOverview(); };
  el("next").onclick = () => { input.stepUp(); loadOverview(); };
  el("next").disabled = date >= today;
  el("status").textContent = "正在读取记录…";
  el("content").setAttribute("aria-busy","true");
  try {
    const [data, report] = await Promise.all([
      api("/api/insights/overview?date="+date+"&days="+days),
      api("/api/reviews/"+date).catch(()=>({error:true})),
    ]);
    data.review=report.review;
    data.reviewError=report.error;
    if (id !== request) return;
    render(data);
    el("content").hidden = false;
    el("content").removeAttribute("aria-busy");
    el("status").textContent = date === today ? "截至 "+clock(data.generated_at) : "历史记录";
  } catch (error) {
    if (id === request) el("content").hidden = true;
    if (id === request) el("status").textContent = "读取失败，请刷新重试 · "+error.message;
  }
}
