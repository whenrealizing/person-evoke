import { api, escapeHtml as esc } from "../api.js";

export function elapsed(seconds) {
  if (seconds == null) return "—";
  const n = Math.round(seconds);
  if (n < 60) return n + " 秒";
  if (n >= 3600) return Math.floor(n/3600) + " 小时 " + Math.floor(n%3600/60) + " 分";
  return Math.floor(n/60) + " 分" + (n%60 ? " " + n%60 + " 秒" : "钟");
}

export function activityRows(items, limit = 4) {
  if (!items?.length) return "<p>暂无前台记录</p>";
  const rows = items.map(a => `<div class="ov-use"><span>${esc(a.label)}</span><b>${elapsed(a.seconds)}</b></div>`);
  return rows.slice(0,limit).join("") + (rows.length > limit
    ? `<details><summary>其余 ${rows.length-limit} 项</summary>${rows.slice(limit).join("")}</details>` : "");
}

const hhmm = t => t.slice(11,16);
const hour = h => String(h%24).padStart(2,"0")+":00";

export function patternView(d) {
  const p = d.patterns;
  const blocks = [...p.blocks].sort((a,b)=>b.seconds-a.seconds);
  const best = blocks[0];
  const cuts = p.interruptions;
  const top = d.best_hours[0];
  const enough = top && top.days >= 3 && top.observed >= 5;
  const samples = d.series.filter(r=>r.screen_minutes).length;
  return `<div class="ov-pair">
    <section class="card"><h2>连续使用与切换</h2>
    <div class="ov-metrics"><div><small>最长连续</small><strong>${best ? elapsed(best.seconds) : "—"}</strong></div>
      <div><small>切到分心类</small><strong>${best ? cuts.length+" 次" : "—"}</strong></div>
      <div><small>返回中位数</small><strong>${elapsed(p.median_seconds)}</strong></div></div>
    ${d.screen.screen_minutes ? `<p>前台应用或站点切换 ${p.switches} 次，其中短暂切出又返回 ${p.quick_returns} 次。切换本身不代表分心。</p>` : ""}
    ${best ? `<p>${hhmm(best.start)}–${hhmm(best.end)} 最长，主要使用${esc(best.activity)}。</p>` : "<p>暂无连续满 5 分钟的学习或创作记录。</p>"}
    ${blocks.length ? `<details><summary>查看 ${blocks.length} 段连续使用</summary>${blocks.map(b=>`<div class="ov-use"><span>${hhmm(b.start)}–${hhmm(b.end)}　${esc(b.activity)}${b.detour_seconds ? "（已扣除往返 "+elapsed(b.detour_seconds)+"）" : ""}</span><b>${elapsed(b.seconds)}</b></div>`).join("")}</details>` : ""}
    ${cuts.length ? `<details open><summary>切出后有 ${p.recovered} 次观察到返回</summary>${cuts.map(c=>`<div class="ov-use"><span>${hhmm(c.at)}　${esc(c.from)} → ${esc(c.to)}</span><b>${c.recovery_seconds == null ? "未确认返回" : elapsed(c.recovery_seconds)+"后返回"}</b></div>`).join("")}</details>` : ""}
    <details><summary>如何统计切换与返回</summary><p>学习或创作类应用连续累计 5 分钟算一段。允许 15 秒采样间隔，空白时间不计入。每段允许一次切到用途未定的工具并在 60 秒内返回原应用，扣除切出时间。紧接着切到分心类应用满 30 秒记一次切出。30 分钟内回到学习或创作类应用并持续 2 分钟，计算从切出到返回的时间。中途缺测超过 1 分钟或未确认返回的记录不计入中位数。切换只统计相隔不超过 15 秒的不同前台应用或站点，排除多应用并行。切到另一应用或站点，累计使用不超过 60 秒就直接返回，记一次短暂往返。</p></details></section>
    <section class="card"><div class="ov-heading"><h2>适合工作的时段</h2><small>近 ${d.series.length} 天 · 有记录 ${samples} 天</small></div>
    <p>${!top ? "暂无完整小时内的连续学习或创作记录。" : enough ? "优先试试 "+hour(top.hour)+"–"+hour(top.hour+1)+" 安排重点任务。" : "目前只展示出现过的专注时段，样本不足以确定最佳时间。"}</p>
    ${d.best_hours.map(h=>`<div class="ov-hour-rank"><div class="ov-heading"><b>${hour(h.hour)}–${hour(h.hour+1)}</b><small>${h.days}/${h.observed} 天 · 日均 ${elapsed(h.mean_seconds)}</small></div>
    <div class="ov-track"><i style="background:var(--ok);width:${h.mean_seconds/36}%"></i></div></div>`).join("")}
    <details><summary>如何比较时段</summary><p>按出现连续学习或创作的天数排序，同频时看日均专注时长。分母为该小时已结束且该小时有前台记录的天数，部分同步会影响结果。至少有 5 天记录、同一时段出现 3 天才推荐。使用时长无法直接衡量产出。</p></details>
    </section></div>`;
}

const plans = {
  bed_social: ["睡前提前 15 分钟停刷社交平台", "睡前一小时社交浏览时长", "按醒来日期统计，需有睡眠和睡前屏幕记录。并行使用单列。"],
  longest: ["每天留一段 25 分钟的单任务时间", "每天最长连续学习或创作时长", "仅统计有至少 30 分钟前台记录的日期。"],
};

export function experimentsView(reports) {
  return `<section class="card" id="ov-experiments">
    <div class="ov-pair">${Object.entries(plans).map(([metric,[title,measure,note]])=>{
      const r = reports[metric], active = r?.status === "active";
      const period = x => x.days ? elapsed(x.median)+"（"+x.days+" 天）" : "暂无有效日";
      const delta = r?.delta;
      const change = delta == null ? "前后各满 3 个有效日再比较" : delta === 0 ? "中位数持平" : (delta > 0 ? "增加 " : "减少 ") + elapsed(Math.abs(delta));
      return `<div class="ov-plan"><h3>${title}</h3><p>${measure} · ${note}</p>
        ${r ? `<p>${active ? "追踪中" : r.status === "complete" ? "已结束" : "已停止"} · 计划 ${r.start} 至 ${r.end}</p>
        <p>此前 7 天　${period(r.before)}<br>追踪期间　${period(r.after)}</p><p><b>${change}</b></p>` : ""}
        <button type="button" class="btn" data-plan="${metric}" data-action="${active ? "stop":"start"}">${active ? "停止追踪" : r ? "重新追踪 7 天" : "开始追踪 7 天"}</button></div>`;
    }).join("")}</div>
    <small>从明天起观察 7 天，与开启前 7 天的中位数比较。今天和缺测日不计入。仅展示最近一次追踪，变化不能证明由建议引起。</small><div role="status" id="ov-feedback"></div></section>`;
}

export function bindExperiments(root, reload) {
  for (const button of root.querySelectorAll("[data-plan]")) {
    button.onclick = async () => {
      button.disabled = true;
      const {plan:metric, action} = button.dataset;
      try {
        await api("/api/insights/experiments", {method:"POST",body:JSON.stringify({metric,action})});
        await reload();
        const tracking = root.querySelector("#ov-tracking");
        if (tracking) tracking.open = true;
        root.querySelector("[data-plan="+metric+"]")?.scrollIntoView({block:"center"});
      } catch (e) {
        button.disabled = false;
        root.querySelector("#ov-feedback").textContent = "无法更新追踪，请重试。"+e.message;
      }
    };
  }
}
