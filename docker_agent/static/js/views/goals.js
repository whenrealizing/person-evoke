import { api, closeModal, escapeHtml, openModal, showToast, withBtn } from "../api.js";
import { state } from "../store.js";

const KIND_TEXT = {
  long_term: "长期目标",
  yearly: "年度项目",
  monthly: "月度重点",
  experiment_30m: "30 分钟尝试",
};

const KIND_CHIP = {
  long_term: "indigo",
  yearly: "blue",
  monthly: "ok",
  experiment_30m: "warn",
};

const PROGRESS_TEXT = {
  study_prep: "学习准备",
  internal_build: "内部推进",
  public_release: "公开发布",
};

const PROGRESS_CHIP = {
  study_prep: "blue",
  internal_build: "warn",
  public_release: "ok",
};

export function setGoalsFilter(kind) {
  state.goalsFilter = kind;
  document.querySelectorAll("#goals-filter-seg .seg-btn").forEach((b) => {
    const active = b.dataset.gfilter === kind;
    b.classList.toggle("active", active);
    b.classList.toggle("amber", active);
  });
  renderGoalsView();
}

export async function loadGoals(onSyncSelect) {
  try {
    const d = await api("/api/goals");
    state.goals = d.goals || [];
    state.outputBalance = d.output_balance || null;
    renderGoalsView();
    onSyncSelect?.();
  } catch (_) {}
}

export function renderGoalsView() {
  const goals = state.goals || [];
  const bal = state.outputBalance || {};
  const counts = bal.counts || {};

  const active = goals.filter(g => g.status === "active" && g.kind !== "long_term");
  document.getElementById("plan-projects").textContent = active.length
    ? `${active.length} 个项目进行中` : "长期方向与项目";
  const empty = !goals.length && !bal.recent_releases?.length &&
    !bal.pending_feedback_releases?.length && !Object.values(counts).some(Boolean);
  document.getElementById("plan-start").classList.toggle("hidden", !empty);
  for (const id of ["plan-filters", "goals-list", "plan-output"]) {
    document.getElementById(id).classList.toggle("hidden", empty);
  }
  // North Star Card
  const nsEl = document.getElementById("goals-north-star-body");
  if (nsEl) {
    const lts = goals.filter((g) => g.kind === "long_term" && g.status === "active");
    nsEl.classList.toggle("hidden", !lts.length);
    if (lts.length) {
      nsEl.innerHTML = `<div class="aim-heading"><h2>长期方向</h2><span>按实际成果复盘</span></div>
        <div class="aim-grid">${lts.reverse().map((g,i)=>`
        <article class="aim-item" style="--tone:${["#9abfff","#79e4c3","#ffbd82","#bfafff"][i%4]}">
          <div class="aim-top"><span>${String(i+1).padStart(2,"0")}</span><strong>${escapeHtml(g.title)}</strong></div>
          <p>${escapeHtml(g.description)}</p>
          ${g.worst_case_warning ? `<small>${escapeHtml(g.worst_case_warning)}</small>`:""}
          <footer>${g.pending_tasks_count || 0} 项待办 · ${g.internal_count || 0} 次推进</footer>
        </article>`).join("")}</div>`;
    }
    const titles=lts.map(g=>g.title).join(" · ");
    const label=document.getElementById("ns-title");
    if (label && titles) label.textContent=titles;
    if(lts.length) document.getElementById("plan-projects").textContent=lts.length+" 个方向 · "+active.length+" 个项目";
    document.getElementById("plan-filters").classList.toggle("hidden",!goals.some(g=>g.kind!=="long_term"));
    document.getElementById("goals-list").classList.toggle("hidden",!goals.some(g=>g.kind!=="long_term"));
    document.getElementById("plan-output").classList.toggle("hidden",!Object.values(counts).some(Boolean) && !bal.recent_releases?.length && !bal.pending_feedback_releases?.length);
  }

  // Output Balance & Pending 3-day Feedback
  const balEl = document.getElementById("goals-output-balance");
  if (balEl) {
    const streak = bal.internal_only_streak_days ?? 0;
    const nudge = bal.needs_public_release_nudge;
    const pendingFb = bal.pending_feedback_releases || [];
    const recentPub = bal.recent_releases || [];

    balEl.innerHTML = `
      <div class="kpi-bento-grid" style="grid-template-columns: repeat(3, minmax(0, 1fr));">
        <div class="kpi-tile">
          <div class="kpi-lbl"><span>学习准备 / 内部推进</span></div>
          <div class="kpi-num">${(counts.study_prep || 0) + (counts.internal_build || 0)}</div>
          <div class="kpi-sub">学习 ${counts.study_prep || 0} 次 · 制作 ${counts.internal_build || 0} 次</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-lbl"><span>公开发布成果</span></div>
          <div class="kpi-num" style="color:var(--ok);">${counts.public_release || 0}</div>
          <div class="kpi-sub">${bal.days_since_last_public_release != null ? `距上次发布 ${bal.days_since_last_public_release} 天` : "尚未有公开发布记录"}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-lbl"><span>连续内部推进</span><span class="chip ${nudge ? "warn" : "ok"}">${nudge ? "需发布" : "均衡"}</span></div>
          <div class="kpi-num" style="color:${nudge ? "var(--amber)" : "var(--ok)"};">${streak} 天</div>
          <div class="kpi-sub">${nudge ? escapeHtml(bal.nudge_message) : "连续仅内部推进天数（阈值 5 天）"}</div>
        </div>
      </div>
      ${pendingFb.length ? `
        <div class="alert-banner" style="margin-top:4px;">
          <div class="col" style="gap:6px;flex:1;">
            <strong>💬 发布已满 3 天 · 待记录外部真实反馈</strong>
            ${pendingFb.map((r) => `
              <div class="row" style="justify-content:space-between;gap:8px;width:100%;">
                <span style="font-size:12.5px;">「${escapeHtml(r.title)}」 (${escapeHtml(r.log_date)})</span>
              </div>
            `).join("")}
          </div>
        </div>` : ""}
      ${state.goalsFilter === "releases" ? `
        <div class="col" style="gap:8px;margin-top:6px;">
          <div class="card-sub" style="font-weight:600;">近期公开发布清单</div>
          ${recentPub.map((r) => `
            <div class="row-card">
              <div style="min-width:0;flex:1;">
                <div class="row" style="gap:6px;">
                  <span class="chip ok">公开发布</span>
                  <strong>${escapeHtml(r.title)}</strong>
                  ${r.project_title ? `<span class="chip">${escapeHtml(r.project_title)}</span>` : ""}
                </div>
                <div class="card-sub" style="margin-top:4px;">
                  发布日期 ${escapeHtml(r.log_date)}
                  ${r.external_feedback ? ` · 外部反馈：${escapeHtml(r.external_feedback)}` : " · 暂无外部反馈"}
                </div>
              </div>
            </div>
          `).join("") || `<div class="empty-state">尚无公开发布记录</div>`}
        </div>` : ""}
    `;
  }

  // Projects List
  const listEl = document.getElementById("goals-list");
  if (!listEl) return;
  if (state.goalsFilter === "releases") {
    listEl.innerHTML = "";
    return;
  }

  const filtered = goals.filter((g) => {
    if (g.kind === "long_term") return false;
    if (state.goalsFilter === "all") return true;
    if (state.goalsFilter === "projects") return g.kind === "yearly" || g.kind === "monthly";
    return g.kind === state.goalsFilter;
  });

  listEl.innerHTML = filtered.map((g) => `
    <div class="card col" style="gap:12px;">
      <div class="row" style="justify-content:space-between;align-items:flex-start;">
        <div style="min-width:0;flex:1;">
          <div class="row" style="gap:6px;">
            <span class="chip ${KIND_CHIP[g.kind] || ""}">${KIND_TEXT[g.kind] || g.kind}</span>
            <span class="chip ${g.status === "completed" ? "ok" : ""}">${g.status === "completed" ? "已完成" : "进行中"}</span>
            ${g.target_date ? `<span class="chip">目标 ${escapeHtml(g.target_date)}</span>` : ""}
          </div>
          <div style="font-size:17px;font-weight:700;margin-top:8px;">${escapeHtml(g.title)}</div>
          ${g.description ? `<div class="card-sub" style="margin-top:4px;">${escapeHtml(g.description)}</div>` : ""}
        </div>
        <div class="row" style="gap:6px;">
        </div>
      </div>

      <div class="col" style="gap:6px;">
        <div class="row" style="justify-content:space-between;font-size:12px;color:var(--muted);">
          <span>内部推进 ${g.internal_count || 0} 次 · <strong style="color:var(--ok);">公开发布 ${g.public_count || 0} 次</strong> · 关联待办 ${g.pending_tasks_count || 0} 项</span>
          <span>${g.progress_pct || 0}%</span>
        </div>
        <div class="progress-pill-track"><div class="progress-pill-fill" style="width:${Math.min(100, g.progress_pct || 0)}%;"></div></div>
      </div>
    </div>
  `).join("") || `<div class="empty-state">暂无符合条件的项目</div>`;
}

export function openWizardModal() {
  openModal("modal-wizard");
}

export async function submitOneDayWizard(btn, hooks = {}) {
  const lt = document.getElementById("wiz-long-term").value.trim();
  if (!lt) return showToast("请填写一句话长期目标", "err");
  await withBtn(btn, "生成中...", async () => {
    try {
      await api("/api/goals/wizard", {
        method: "POST",
        body: JSON.stringify({
          long_term_goal: lt,
          worst_case_warning: document.getElementById("wiz-worst-case").value.trim(),
          yearly_project: document.getElementById("wiz-yearly").value.trim(),
          monthly_project: document.getElementById("wiz-monthly").value.trim(),
          experiment_30m: document.getElementById("wiz-exp").value.trim(),
          first_step_8m: document.getElementById("wiz-step8m").value.trim(),
        }),
      });
      closeModal("modal-wizard");
      showToast("一日目标梳理已落地，并生成了今日起步任务", "ok");
      await loadGoals();
      hooks.onUpdated?.();
    } catch (e) {
      showToast("提交失败: " + e.message, "err");
    }
  });
}

export function openGoalModal(goalId = null) {
  state.editingGoalId = goalId;
  const g = goalId != null ? (state.goals || []).find((x) => x.id === goalId) : null;
  document.getElementById("goal-modal-title").textContent = g ? "编辑目标 / 项目" : "新建目标 / 项目";
  document.getElementById("goal-kind").value = g ? g.kind : "monthly";
  document.getElementById("goal-title").value = g ? g.title : "";
  document.getElementById("goal-desc").value = g ? (g.description || "") : "";
  document.getElementById("goal-worst").value = g ? (g.worst_case_warning || "") : "";
  document.getElementById("goal-target-date").value = g ? (g.target_date || "") : "";
  document.getElementById("goal-pct").value = g ? (g.progress_pct ?? 0) : 0;
  document.getElementById("goal-status").value = g ? (g.status || "active") : "active";
  openModal("modal-goal");
}

export async function submitGoalForm(btn, hooks = {}) {
  const title = document.getElementById("goal-title").value.trim();
  if (!title) return showToast("请输入名称", "err");
  const body = {
    kind: document.getElementById("goal-kind").value,
    title,
    description: document.getElementById("goal-desc").value.trim(),
    worst_case_warning: document.getElementById("goal-worst").value.trim(),
    target_date: document.getElementById("goal-target-date").value.trim(),
    progress_pct: Number(document.getElementById("goal-pct").value || 0),
    status: document.getElementById("goal-status").value,
  };
  await withBtn(btn, "保存中...", async () => {
    try {
      if (state.editingGoalId != null) {
        await api(`/api/goals/${state.editingGoalId}`, { method: "PUT", body: JSON.stringify(body) });
      } else {
        await api("/api/goals", { method: "POST", body: JSON.stringify(body) });
      }
      closeModal("modal-goal");
      showToast("目标/项目已保存", "ok");
      await loadGoals();
      hooks.onUpdated?.();
    } catch (e) {
      showToast("保存失败: " + e.message, "err");
    }
  });
}

export async function deleteGoalItem(goalId, hooks = {}) {
  if (!confirm("确认删除该项目/目标？关联任务将保留但取消关联。")) return;
  try {
    await api(`/api/goals/${goalId}`, { method: "DELETE" });
    showToast("已删除", "ok");
    await loadGoals();
    hooks.onUpdated?.();
  } catch (e) {
    showToast("删除失败: " + e.message, "err");
  }
}

export function openProjectLogModal(projectId, title = "") {
  state.loggingProjectId = projectId;
  document.getElementById("plog-modal-sub").textContent = `所属项目：${title}`;
  document.getElementById("plog-type").value = "internal_build";
  document.getElementById("plog-title").value = "";
  document.getElementById("plog-detail").value = "";
  document.getElementById("plog-url").value = "";
  openModal("modal-project-log");
}

export async function submitProjectLog(btn, hooks = {}) {
  const pid = state.loggingProjectId;
  if (!pid) return;
  const title = document.getElementById("plog-title").value.trim();
  if (!title) return showToast("请输入进展内容", "err");
  const ptype = document.getElementById("plog-type").value;
  await withBtn(btn, "保存中...", async () => {
    try {
      await api(`/api/goals/${pid}/logs`, {
        method: "POST",
        body: JSON.stringify({
          progress_type: ptype,
          title,
          detail: document.getElementById("plog-detail").value.trim(),
          release_url: document.getElementById("plog-url").value.trim(),
        }),
      });
      closeModal("modal-project-log");
      showToast(ptype === "public_release" ? "公开发布已记录！3 天后将提醒补充外部反馈" : "进展已记录", "ok");
      await loadGoals();
      hooks.onUpdated?.();
    } catch (e) {
      showToast("记录失败: " + e.message, "err");
    }
  });
}

export async function submitReleaseFeedback(logId, btn) {
  const inp = document.getElementById(`fb-input-${logId}`);
  const val = (inp?.value || "").trim();
  if (!val) return showToast("请填写一句外部反馈", "err");
  await withBtn(btn, "...", async () => {
    try {
      await api(`/api/goals/logs/${logId}/feedback`, {
        method: "PUT",
        body: JSON.stringify({ external_feedback: val }),
      });
      showToast("外部反馈已归档", "ok");
      await loadGoals();
    } catch (e) {
      showToast("记录失败: " + e.message, "err");
    }
  });
}
