import { escapeHtml as esc, todayDateStr } from "../api.js";
import { state } from "../store.js";

const el = id => document.getElementById(id);
const clock = text => text?.slice(11, 16) || "";
const pad = n => String(n).padStart(2, "0");
const hm = sec => pad(Math.floor(sec / 3600)) + ":" + pad(Math.floor(sec / 60) % 60);
const seconds = text => Number(text.slice(11,13))*3600 + Number(text.slice(14,16))*60 + Number(text.slice(17,19) || 0);
const duration = m => m < 1 ? "不足 1 分钟" : (m >= 60 ? Math.floor(m/60) + " 小时 " : "") + (m % 60 ? m % 60 + " 分钟" : "");

export function taskDay(t) {
  return t.scheduled_date || t.scheduled_time?.slice(0,10) || t.deadline?.slice(0,10) || "";
}

// The API uses local wall times. Count simultaneous device intervals only once.
export function unionSeconds(rows) {
  let total = 0, end = 0;
  for (const r of [...rows].sort((a,b) => a.start - b.start)) {
    total += Math.max(0, r.end - Math.max(r.start, end));
    end = Math.max(end, r.end);
  }
  return total;
}

export function summarizeDay(date, wake, segments, workouts) {
  const from = wake?.startsWith(date) ? seconds(wake) : 0;
  const rows = [], devices = new Map(), events = [];
  if (wake?.startsWith(date)) events.push({start:from, label:"醒来", note:"手环睡眠记录"});
  for (const s of segments) {
    if (!["focus","neutral","distraction","app_usage"].includes(s.state) || !s.ended_at?.startsWith(date)) continue;
    const start = Math.max(from, s.started_at.startsWith(date) ? seconds(s.started_at) : 0);
    const end = seconds(s.ended_at);
    if (!(end > start)) continue;
    const key = s.primary_device || s.device_name;
    if (!devices.has(key)) devices.set(key, {name:s.device_name || "未知设备", rows:[]});
    const row = {start, end, title:s.title || "设备使用", device:devices.get(key).name};
    devices.get(key).rows.push(row);
    rows.push(row);
  }
  // Split long sessions at bucket boundaries so group totals cannot overlap.
  const groups = new Map();
  for (const row of rows.sort((a,b) => a.start - b.start)) {
    for (let start = row.start; start < row.end;) {
      const bucket = Math.floor((start - from) / 1800);
      const end = Math.min(row.end, from + (bucket + 1) * 1800);
      if (!groups.has(bucket)) groups.set(bucket, {start, rows:[]});
      groups.get(bucket).rows.push({...row, start, end});
      start = end;
    }
  }
  for (const g of groups.values()) {
    const apps = [...new Set(g.rows.map(r => r.title))];
    const names = [...new Set(g.rows.map(r => r.device))];
    events.push({start:g.start, label:apps.slice(0,3).join("、") + (apps.length > 3 ? " 等" : ""),
      note:names.join(" / ") + " · " + duration(Math.round(unionSeconds(g.rows)/60))});
  }
  for (const w of workouts) {
    if (w.started_at?.startsWith(date) && seconds(w.started_at) >= from) {
      events.push({start:seconds(w.started_at), label:w.title || w.sport_type || "运动", note:"运动 · " + duration(Math.round(w.duration_min))});
    }
  }
  return {events:events.sort((a,b) => a.start-b.start), total:unionSeconds(rows),
    devices:[...devices.values()].map(d => ({name:d.name, sec:unionSeconds(d.rows)})).sort((a,b)=>b.sec-a.sec)};
}

export function renderDay() {
  const wb = state.workbench;
  if (!wb) return;
  const {date, energy:e} = wb;
  const wake = e.wakeup_at?.startsWith(date) ? e.wakeup_at : "";
  const level = {high:"较好",normal:"平稳",low:"偏低"}[e.energy_level] || "待评估";
  el("day-sentence").textContent = wake && e.sleep_minutes
    ? `${clock(e.bed_at)} 入睡，睡了 ${duration(e.sleep_minutes).trim()}，${clock(wake)} 醒来，预计今天精力${level}（${e.energy_score}/100）。`
    : "还没有今天醒来的睡眠记录，暂时无法根据昨晚睡眠判断今天的状态。";
  const review = wb.latest_review;
  if (review?.review_date === date && review.source === "ai_mcp" && review.health_analysis?.trim()) {
    const sentence = review.health_analysis.trim().split(/(?<=[。！？])|\n/)[0];
    el("day-sentence").textContent = "今日复盘 · " + sentence;
  }
  const data = state.todayTimeline?.date === date ? state.todayTimeline : null;
  const movement = state.workoutsOverview;
  const day = summarizeDay(date, wake, data?.segments || [], movement?.workouts || []);
  el("day-range").textContent = wake ? "醒来之后" : "今天的活动";
  const events = el("day-events");
  el("day-jump").textContent = wb.workbench_state === "ready" ? "看进度 ↓" : "查看安排 ↓";
  const html = day.events.map(r => `<div><time>${hm(r.start)}</time><div><strong>${esc(r.label)}</strong><small>${esc(r.note)}</small></div></div>`).join("")
    || "暂时没有活动记录";
  if (events.innerHTML !== html) events.innerHTML = html;
  el("day-total").textContent = day.total ? duration(Math.round(day.total/60)) : "—";
  el("day-devices").innerHTML = day.devices.map(d => `<div class="device-line"><span>${esc(d.name)}</span><i><b style="width:${100*d.sec/day.total}%"></b></i><span>${duration(Math.round(d.sec/60))}</span></div>`).join("") +
    `<small>${data ? (day.total ? (wake ? "醒来后" : "今天零点起") + " · 同时使用只计一次，已排除空闲" : "暂无设备使用记录") : "今日设备记录暂不可用"}</small>`;
  const t = movement?.today?.date === date ? movement.today : null;
  el("day-movement").textContent = t ? Number(t.steps).toLocaleString() + " 步" : "暂无记录";
  el("day-sport").textContent = t ? (t.workout_count ? t.workout_count + " 次运动 · " + duration(Math.round(t.workout_minutes)) : "暂无运动记录") + " · " + t.distance_km + " km" : "";
  const h = state.healthMetrics?.latest || {};
  el("day-pulse").textContent = h.heart_rate_at?.startsWith(date) ? h.heart_rate_bpm + " 次/分 · " + clock(h.heart_rate_at) : "暂无今日心率";
  el("day-vitals").textContent = [h.spo2_at?.startsWith(date) && "血氧 " + h.spo2_percent + "%", h.stress_at?.startsWith(date) && "压力 " + h.stress_score].filter(Boolean).join(" · ") || "暂无今日血氧和压力";
}

export function renderSleepWeek(sessions) {
  const values = new Map();
  for (const s of sessions) {
    const date = s.wakeup_at?.slice(0,10);
    values.set(date, Math.max(values.get(date) || 0, s.total_minutes || 0));
  }
  const today = state.workbench?.date || todayDateStr();
  const days = Array.from({length:7}, (_,i) => {
    const d = new Date(today + "T12:00:00");
    d.setDate(d.getDate() + i - 6);
    const label = pad(d.getMonth()+1) + "-" + pad(d.getDate());
    return {label, m:values.get(d.getFullYear() + "-" + label)};
  });
  const max = Math.max(480, ...days.map(d=>d.m || 0));
  el("sleep-week").innerHTML = days.map(({label,m}) => `<div><strong>${m ? Math.floor(m/60)+":"+pad(m%60) : "—"}</strong><i style="height:${m ? 74*m/max : 2}px"></i>${label}</div>`).join("");
  const delta = days[6].m - days[5].m;
  el("sleep-delta").textContent = Number.isFinite(delta) ? (delta ? "比昨天" + (delta>0?"多":"少") + Math.abs(delta) + " 分钟" : "与昨天相同") : "按醒来日期显示最长一段睡眠 · — 表示缺测";
}


export function activityTime(seconds) {
  if (seconds < 60) return Math.floor(seconds) + " 秒";
  return duration(Math.floor(seconds / 60)).trim();
}

// Workbench priorities and the current time slot serve different purposes.
export function selectPlan(tasks, now = new Date()) {
  const date = now.getFullYear() + "-" + pad(now.getMonth()+1) + "-" + pad(now.getDate());
  const minute = now.getHours()*60 + now.getMinutes();
  const slots = [];
  let fallback;
  for (const task of tasks) {
    if (task.status === "completed" || task.status === "overdue" || (taskDay(task) && taskDay(task) !== date)) continue;
    const start = task.scheduled_time?.startsWith(date) ? seconds(task.scheduled_time)/60 : null;
    const deadline = task.deadline?.startsWith(date) ? seconds(task.deadline)/60 : null;
    if (deadline !== null && deadline <= minute) continue;
    if (start === null) {
      fallback ||= task;
      continue;
    }
    const end = deadline ?? (task.planned_minutes > 0 ? start + Number(task.planned_minutes) : 1440);
    if (end <= minute) continue;
    slots.push({task, start, end, timed:deadline !== null || task.planned_minutes > 0});
  }
  const current = slots.filter(s => s.start <= minute).sort((a,b) => b.start-a.start)[0];
  const slot = current || slots.sort((a,b) => a.start-b.start)[0];
  if (!slot) return {task:fallback, label:fallback ? "今日待办" : "当前没有安排"};
  const range = clock(slot.task.scheduled_time) + (slot.timed ? "–" + hm(slot.end*60) : "");
  return {task:slot.task, label:(current ? "当前计划" : "下一项计划") + " · " + range,
    countdown:current ? (slot.timed ? "距计划结束" : "") : "距计划开始",
    minutes:Math.ceil((current ? slot.end : slot.start) - minute)};
}

export function liveScreen(cur, now = Date.now()) {
  const sampled = Date.parse((cur?.updated_at || "").replace(" ", "T"));
  if (!Number.isFinite(sampled) || now - sampled > 45000) return ["等待电脑更新", ""];
  if (cur.screen_locked || cur.status === "locked") return ["已锁屏", ""];
  if (cur.status === "idle") return ["电脑空闲", ""];
  const app = cur.activity_description || cur.display_label || cur.app_name || "等待电脑更新";
  const title = cur.tab_title || cur.window_title || "";
  return [app, title === app || title === cur.app_name ? "" : title];
}

export function renderLiveScreen(cur) {
  const [app, title] = liveScreen(cur);
  el("live-screen-app").textContent = app;
  el("live-screen-title").textContent = title;
  el("live-screen").classList.toggle("active", cur?.status === "active" && !!cur.app_name && app !== "等待电脑更新");
}

export function renderScreenActivity(wb, now = new Date()) {
  const tasks = wb.top_tasks || [];
  const plan = selectPlan([...tasks, ...Array.from(state.tasks.values()).filter(t => !tasks.some(p => p.id === t.id))], now);
  const {task} = plan;
  const activities = wb.screen_activities || [];
  const current = activities.find(a => a.active);
  if (!state.activeFocus) {
    el("focus-title").value = wb.workbench_state === "ready" && task ? task.title : "自由专注";
    el("focus-strict-sel").value = task?.strictness || "normal";
  }
  el("day-priority").textContent = plan.label;
  el("wb-hero-task-title").textContent = task?.title || "自由专注";
  const timing = [task?.subject, task?.planned_minutes && `计划 ${task.planned_minutes} 分钟`,
    task?.deadline?.startsWith(wb.date) && `${clock(task.deadline)} 截止`];
  el("wb-micro-step-text").textContent = task?.first_step_8m || timing.filter(Boolean).join(" · ");
  el("manual-focus").querySelector("summary").textContent = task && wb.workbench_state === "ready"
    ? "为计划任务手动计时" : "手动计时";
  el("activity-clock").classList.toggle("hidden", (!current && !plan.countdown) || wb.workbench_state !== "ready");
  if (current && !plan.countdown) {
    el("activity-when").textContent = current.label;
    el("activity-duration").textContent = activityTime(current.seconds);
    el("activity-label").textContent = "今日累计";
  } else if (plan.countdown) {
    el("activity-when").textContent = plan.countdown;
    el("activity-duration").textContent = duration(plan.minutes).trim();
    el("activity-label").textContent = "当前时间 " + pad(now.getHours()) + ":" + pad(now.getMinutes());
  }
  el("detected-activities").innerHTML = activities.map(a =>
    `<span class="${a.active ? "current" : ""}">${a.active ? "正在进行 · " : ""}${esc(a.label)} · 今日累计 ${activityTime(a.seconds)}${a.active ? "" : " · 上次 " + esc(clock(a.last_at))}</span>`
  ).join("") || "尚未识别到学习、开发、看盘或写帖活动";
}
