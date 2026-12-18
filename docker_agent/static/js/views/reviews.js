import { activityTime } from "./day.js";
import { api, closeModal, escapeHtml, fmtDurMin, openModal, showToast, todayDateStr, withBtn } from "../api.js";
import { state } from "../store.js";

const STRATEGY_LABEL = {
  micro_8m: "8 分钟起步拆解",
  three_choice_prompt: "分心三选一交互",
  rest_stretch: "过劳起身提醒",
  choice_stuck: "卡点求助拆解",
  choice_tired: "15 分钟正式休息",
  choice_research: "临时白名单查资料",
};

export async function loadReviewBundle(dateStr = "") {
  const inp = document.getElementById("rev-date-input");
  const target = dateStr || (inp && inp.value) || todayDateStr();
  if (inp && !inp.value) inp.value = target;
  try {
    const d = await api(`/api/review/bundle?date=${encodeURIComponent(target)}&days=7`);
    if (inp?.value !== target) return;
    state.reviewBundle = d;
    renderReviewBundleUI();
  } catch (_) {}
}

export async function loadReviewsHistory() {
  try {
    const d = await api("/api/reviews?limit=14");
    state.reviewsList = d.reviews || [];
    renderReviewsHistoryList();
  } catch (_) {}
}

export async function loadNotes() {
  try {
    const d = await api("/api/notes?limit=40");
    state.notesList = d.notes || [];
    renderNotesList();
  } catch (_) {}
}

export function renderReviewBundleUI() {
  const b = state.reviewBundle;
  if (!b) return;
  document.getElementById("review-activities").textContent = (b.screen_activities || [])
    .map(a => a.label + " " + activityTime(a.seconds)).join("　·　");
  const en = b.energy || {};
  const scr = b.screen_and_learning || {};
  const ft = b.focus_and_tasks || {};
  const cp = ft.core_progress || {};
  const inter = (b.interventions && b.interventions.stats) || {};

  const kpiEl = document.getElementById("rev-objective-kpis");
  if (kpiEl) {
    kpiEl.innerHTML = `
      <div class="kpi-tile">
        <div class="kpi-lbl"><span>当日精力评分</span><span class="chip ${en.energy_level === "low" ? "indigo" : "ok"}">${en.energy_level === "low" ? "低精力" : (en.energy_level === "high" ? "高精力" : "正常")}</span></div>
        <div class="kpi-num">${en.energy_score ?? "--"}</div>
        <div class="kpi-sub">${en.sleep_minutes != null ? `睡眠 ${fmtDurMin(en.sleep_minutes)}` : "暂无睡眠数据"}</div>
      </div>
      <div class="kpi-tile">
        <div class="kpi-lbl"><span>核心专注时长</span><span class="chip ${cp.core_completed ? "ok" : "blue"}">${cp.percent ?? 0}%</span></div>
        <div class="kpi-num" style="color:var(--ok);">${cp.done_minutes ?? 0}m</div>
        <div class="kpi-sub">目标 ${cp.target_minutes ?? 60}m · 完成任务 ${(ft.completed_today || []).length} 项</div>
      </div>
      <div class="kpi-tile">
        <div class="kpi-lbl"><span>学习与创作占前台时长</span><span class="chip blue">${scr.foreground_share_percent == null ? "—" : scr.foreground_share_percent + "%"}</span></div>
        <div class="kpi-num">${Math.round((scr.study_minutes || 0) + (scr.build_minutes || 0))}m</div>
        <div class="kpi-sub">创作 ${scr.build_minutes ?? 0}m · 学习 ${scr.study_minutes ?? 0}m · 分心 ${scr.distraction_minutes ?? 0}m</div>
      </div>
      <div class="kpi-tile">
        <div class="kpi-lbl"><span>分心选择与切换</span><span class="chip">近10m ${scr.window_switches_10m ?? 0}次</span></div>
        <div class="kpi-num">${(inter.choice_counts?.stuck || 0) + (inter.choice_counts?.tired || 0) + (inter.choice_counts?.research || 0)}</div>
        <div class="kpi-sub">卡住 ${inter.choice_counts?.stuck || 0} · 累了 ${inter.choice_counts?.tired || 0} · 查资料 ${inter.choice_counts?.research || 0}</div>
      </div>
    `;
  }

  // AI Analysis Display & Form Prefill
  const rev = b.review;
  const aiBox = document.getElementById("rev-ai-report-box");
  if (aiBox) {
    if (rev && (rev.summary_md || rev.health_analysis || rev.learning_analysis || rev.output_analysis)) {
      aiBox.innerHTML = `
        <div class="row" style="justify-content:space-between;">
          <span class="chip ${rev.source === "ai_mcp" ? "indigo" : "blue"}">${rev.source === "ai_mcp" ? "AI 深度复盘归档" : "手动复盘记录"}</span>
          <span class="card-sub">更新于 ${escapeHtml((rev.updated_at || "").slice(5, 16))}</span>
        </div>
        ${rev.summary_md ? `<div class="analysis-block"><div class="lbl">总览结论</div><div class="txt">${escapeHtml(rev.summary_md)}</div></div>` : ""}
        <div class="grid-3" style="gap:10px;">
          ${rev.health_analysis ? `<div class="analysis-block"><div class="lbl">健康与作息</div><div class="txt">${escapeHtml(rev.health_analysis)}</div></div>` : ""}
          ${rev.learning_analysis ? `<div class="analysis-block"><div class="lbl">学习与专注</div><div class="txt">${escapeHtml(rev.learning_analysis)}</div></div>` : ""}
          ${rev.output_analysis ? `<div class="analysis-block"><div class="lbl">项目与产出</div><div class="txt">${escapeHtml(rev.output_analysis)}</div></div>` : ""}
        </div>
        ${rev.suggestions?.length ? `<div class="analysis-block coach-list"><div class="lbl">行动建议</div><ol>${rev.suggestions.map(t=>`<li>${escapeHtml(t)}</li>`).join("")}</ol></div>` : ""}
        ${rev.next_first_step ? `<div class="micro-step-box"><span>明日第一步 · 8 分钟　<strong>${escapeHtml(rev.next_first_step)}</strong></span></div>` : ""}
      `;
    } else {
      aiBox.innerHTML = `
        <div class="empty-state">
          这一天还没有保存复盘。
        </div>`;
    }
  }

  // Strategy Effectiveness
  const stEl = document.getElementById("rev-strategy-stats");
  if (stEl) {
    const rows = inter.summary || [];
    stEl.innerHTML = rows.map((r) => `
      <div class="row-card">
        <div>
          <strong>${escapeHtml(STRATEGY_LABEL[r.strategy] || r.strategy)}</strong>
          <div class="card-sub">触发 ${r.total} 次 · 已评估 ${r.evaluated} 次 · 15 分钟内进入专注 ${r.succeeded} 次</div>
        </div>
        <span class="chip ${r.success_rate_pct != null && r.success_rate_pct >= 50 ? "ok" : "blue"}">
          ${r.success_rate_pct != null ? `有效率 ${r.success_rate_pct}%` : "积累样本中"}
        </span>
      </div>
    `).join("") || `<div class="empty-state">系统在运行两周后将自动统计各类提醒在不同精力状态下的有效率</div>`;
  }
}

export function renderReviewsHistoryList() {
  const el = document.getElementById("rev-history-list");
  if (!el) return;
  const list = state.reviewsList || [];
  el.innerHTML = list.map((r) => `
    <div class="row-card" style="cursor:pointer;" onclick="selectReviewDate('${escapeHtml(r.review_date)}')">
      <div style="min-width:0;flex:1;">
        <div class="row" style="gap:6px;">
          <strong>${escapeHtml(r.review_date)}</strong>
          <span class="chip ${r.energy_level === "low" ? "indigo" : "ok"}">精力 ${r.energy_score ?? "--"}</span>
          <span class="chip blue">专注 ${r.core_focus_minutes ?? 0}m</span>
          <span class="chip">${r.source === "ai_mcp" ? "AI" : "手动"}</span>
        </div>
        <div class="card-sub" style="margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">
          ${escapeHtml(r.summary_md || r.next_first_step || "点击查看详细复盘")}
        </div>
      </div>
    </div>
  `).join("") || `<div class="empty-state">暂无历史复盘记录</div>`;
}

export function selectReviewDate(dStr) {
  const inp = document.getElementById("rev-date-input");
  if (inp) inp.value = dStr;
  loadReviewBundle(dStr);
}

export async function saveManualReview(btn, hooks = {}) {
  const dStr = document.getElementById("rev-date-input")?.value || todayDateStr();
  const qa = [...document.querySelectorAll(".rev-qa-ans")]
    .map((el) => ({ q: el.dataset.q, a: el.value.trim() }))
    .filter((x) => x.a);
  const summary = document.getElementById("rev-summary-input").value.trim();
  const nextStep = document.getElementById("rev-next-step-input").value.trim();
  await withBtn(btn, "保存中...", async () => {
    try {
      await api(`/api/reviews/${encodeURIComponent(dStr)}`, {
        method: "PUT",
        body: JSON.stringify({
          summary_md: summary,
          qa,
          next_first_step: nextStep,
          source: "manual",
        }),
      });
      showToast("复盘已归档并锁定明日第一步", "ok");
      await loadReviewBundle(dStr);
      await loadReviewsHistory();
      hooks.onUpdated?.();
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
    }
  });
}

export function copyAiReviewPrompt() {
  copyAgentSkillPrompt("review");
}

export function copyAgentSkillPrompt(mode = "review") {
  const dStr = document.getElementById("rev-date-input")?.value || todayDateStr();
  let prompt = "";
  let label = "";
  if (mode === "goals") {
    label = "目标方向校准";
    prompt = `请使用 person-evoke-coach skill：先调用 evoke_get_review_bundle(days=7)、evoke_get_workouts(days=7) 和 evoke_get_goals() 查看我最近的睡眠、运动、屏幕专注与项目产出平衡；分析我当前的大方向和月度项目是否偏离，给出调整建议并向我确认，确认后通过 evoke_upsert_goal 实时同步回 Person Evoke。`;
  } else if (mode === "plan") {
    label = "今日计划同步";
    prompt = `请使用 person-evoke-coach skill：先调用 evoke_get_review_bundle(date="${dStr}", days=7)、evoke_get_workouts(days=7) 和 evoke_get_schedule() 读取我昨晚睡眠、精力状态、近期运动与未完成事项；帮我制定今天最多 3 项核心待办（含 8 分钟起步第一步）和今日时间排期，我确认后请通过 evoke_apply_review_plan 和 evoke_upsert_schedule 实时同步回 Person Evoke。`;
  } else {
    label = "每日复盘同步";
    prompt = `请使用 person-evoke-coach skill：先调用 evoke_get_review_bundle(date="${dStr}", days=7) 和 evoke_get_workouts(days=7) 全面读取我今天及近期的健康睡眠、运动、屏幕专注与项目产出，给出简明客观分析并问我 2-3 个确认问题；我回复后请通过 evoke_save_daily_review、evoke_apply_review_plan 和 evoke_save_note 帮我写回复盘档案、笔记与明日第一步。`;
  }
  navigator.clipboard?.writeText(prompt);
  showToast(`已复制「${label}」Agent 指令，粘贴到 Antigravity / Codex 对话即可`, "ok");
}

export function renderNotesList() {
  const el = document.getElementById("notes-list");
  if (!el) return;
  const notes = state.notesList || [];
  el.innerHTML = notes.map((n) => `
    <div class="note-card">
      <div class="row" style="justify-content:space-between;align-items:flex-start;">
        <div style="min-width:0;flex:1;">
          <div class="row" style="gap:6px;">
            <strong>${escapeHtml(n.title)}</strong>
            <span class="chip ${n.source === "external_ai" ? "indigo" : (n.source === "review" ? "blue" : "")}">
              ${n.source === "external_ai" ? "外部 AI 同步" : (n.source === "review" ? "复盘沉淀" : "手动笔记")}
            </span>
            ${(n.tags || []).map((t) => `<span class="chip">${escapeHtml(t)}</span>`).join("")}
          </div>
          ${n.content ? `<div class="card-sub" style="margin-top:6px;white-space:pre-wrap;color:var(--text-2);">${escapeHtml(n.content)}</div>` : ""}
        </div>
        <div class="row" style="gap:6px;">
          ${n.converted_project_id ? `<span class="chip ok">已转项目 #${n.converted_project_id}</span>` : ""}
        </div>
      </div>
    </div>
  `).join("") || `<div class="empty-state">暂无笔记</div>`;
}

export function openNoteModal() {
  document.getElementById("note-title").value = "";
  document.getElementById("note-content").value = "";
  document.getElementById("note-tags").value = "";
  document.getElementById("note-source").value = "manual";
  openModal("modal-note");
}

export async function submitNoteForm(btn) {
  const title = document.getElementById("note-title").value.trim();
  if (!title) return showToast("请输入笔记标题", "err");
  const tags = document.getElementById("note-tags").value
    .split(/[,，\s]+/)
    .map((x) => x.trim())
    .filter(Boolean);
  await withBtn(btn, "保存中...", async () => {
    try {
      await api("/api/notes", {
        method: "POST",
        body: JSON.stringify({
          title,
          content: document.getElementById("note-content").value.trim(),
          tags,
          source: document.getElementById("note-source").value,
          review_date: todayDateStr(),
        }),
      });
      closeModal("modal-note");
      showToast("思考笔记已保存", "ok");
      await loadNotes();
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
    }
  });
}

export async function convertNoteToProject(noteId, btn, hooks = {}) {
  await withBtn(btn, "转换中...", async () => {
    try {
      const d = await api(`/api/notes/${noteId}/convert-project`, {
        method: "POST",
        body: JSON.stringify({ kind: "monthly" }),
      });
      showToast(`已转为项目「${d.project?.title || ""}」`, "ok");
      await loadNotes();
      hooks.onConverted?.();
    } catch (e) {
      showToast("转换失败: " + e.message, "err");
    }
  });
}

export async function deleteNoteItem(noteId) {
  try {
    await api(`/api/notes/${noteId}`, { method: "DELETE" });
    showToast("笔记已删除", "ok");
    await loadNotes();
  } catch (e) {
    showToast("删除失败: " + e.message, "err");
  }
}
