import {escapeHtml as esc} from "../api.js";
import {elapsed} from "./focusPatterns.js";

const paths = {
  moon:'M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10Z',
  screen:'M4 4h16q2 0 2 2v10q0 2-2 2H4q-2 0-2-2V6q0-2 2-2ZM8 22h8m-4-4v4',
  walk:'M15 4a1.5 1.5 0 1 0 0-3 1.5 1.5 0 1 0 0 3ZM5 12l2-4 5-1 4 5 4 1m-8-6-2 8 5 3 1 4m-6-7-2 4-4 2',
  bolt:'m14 2-10 12h7l-1 8 10-13h-7Z',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0ZM12 7v5l3 2',
  sun:'M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0ZM12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4',
  refresh:'M20 5v6h-6M4 19v-6h6M20 11A8 8 0 0 0 5 8m-1 5a8 8 0 0 0 15 3',
  arrow:'M4 12h16m-6-6 6 6-6 6',
  layers:'m2 7 10-5 10 5-10 5Zm0 5 10 5 10-5M2 17l10 5 10-5',
};
export const icon = name => `<svg class="ov-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;

function compact(minutes) {
  if (minutes == null) return "—";
  const n = Math.round(minutes);
  return (n>=60 ? Math.floor(n/60)+"<em>时</em>" : "") + n%60 + "<em>分</em>";
}

function dial(rate) {
  const ticks = Array.from({length:60},(_,i)=>`<path transform="rotate(${6*i} 80 80)" d="M80 3v${i%5?3:6}"/>`).join("");
  return `<div class="ov-dial"><svg viewBox="0 0 160 160" aria-hidden="true">
    <defs><linearGradient id="ov-mint" x1="0" x2="1" y1="1" y2="0"><stop stop-color="#67b8ff"/><stop offset="1" stop-color="#74f5c2"/></linearGradient></defs>
    <g stroke="#9cdedb" opacity=".45">${ticks}</g>
    <circle cx="80" cy="80" r="63" fill="none" stroke="#ffffff15" stroke-width="10"/>
    ${rate ? `<circle class="ov-arc" cx="80" cy="80" r="63" fill="none" stroke="url(#ov-mint)" transform="rotate(-90 80 80)" stroke-width="10" stroke-linecap="round" pathLength="100" stroke-dasharray="${rate} 100"/>` : ""}
    </svg><div><strong>${rate==null?"—":rate+"<em>%</em>"}</strong><span>学习与创作占比</span></div></div>`;
}

export function summary(d) {
  const r=d.series.at(-1), s=d.screen;
  const values=[
    ["moon","主睡眠",compact(r.sleep_minutes),d.bed_at ? d.bed_at.slice(11,16)+" – "+d.wakeup_at.slice(11,16) : "暂无睡眠记录","#bab2ff"],
    ["screen","屏幕使用",compact(s.screen_minutes||null),s.screen_minutes ? "已扣除多端重叠" : "暂无记录","#83caff"],
    ["bolt","最长连续",compact(d.patterns.longest_seconds/60||null),d.patterns.blocks.length ? "共 "+d.patterns.blocks.length+" 段" : "暂无连续记录","#74e3c0"],
    ["walk","步数",r.steps_recorded?r.steps.toLocaleString():"—",r.workout_minutes?"运动 "+r.workout_minutes+" 分钟":"暂无运动记录","#ffc082"],
  ];
  return `<div class="ov-hero">${dial(s.foreground_share_percent)}<div class="ov-vitals">${values.map(([symbol,label,value,info,color])=>`
    <div style="--ink:${color}"><span>${icon(symbol)}${label}</span><strong>${value}</strong><small>${info}</small></div>`).join("")}</div></div>`;
}

const colors={build_output:"#69ddbb",study_input:"#69ddbb",neutral:"#8095ad",distraction:"#ffb777",mixed:"#77bcff"};
let badgeId=0;
function badge(label) {
  const app=label.split(" · ").at(-1);
  const logos={
    X:'<path fill="currentColor" d="M3 3h5.6l4.6 6.2L18.6 3H21l-6.7 7.7L21.5 21H16l-5-7-6 7H2.5l7.4-8.5ZM6.1 4.6l10.7 14.8h1.7L7.8 4.6Z"/>',
    Gemini:'<path fill="url(#ov-gem)" d="M12 0Q13 11 24 12 13 13 12 24 11 13 0 12 11 11 12 0"/><defs><linearGradient id="ov-gem" x2=".85" y2="1"><stop stop-color="#ff8080"/><stop offset=".5" stop-color="#b495ff"/><stop offset="1" stop-color="#46beff"/></linearGradient></defs>',
    Binance:'<path fill="#ffcf45" d="m12 1 6 6-2.4 2.4L12 5.8 8.4 9.4 6 7Zm0 22-6-6 2.4-2.4 3.6 3.6 3.6-3.6L18 17ZM1 12l3-3 3 3-3 3Zm8 0 3-3 3 3-3 3Zm8 0 3-3 3 3-3 3Z"/>',
    Feishu:'<path fill="#5ed2af" d="M1 6q10 7 17 3l-8 8Z"/><path fill="#5aaaff" d="M4 17Q16 12 22 2q1 17-14 19Z"/>',
    微信:'<g fill="#73df9c"><ellipse cx="9" cy="10" rx="8" ry="6.5"/><ellipse cx="16" cy="15" rx="7" ry="5.5" stroke="#232933"/></g><path stroke="#18332e" stroke-width="2" stroke-linecap="round" d="M6 9h.1M11 9h.1m2 5h.1m4 0h.1"/>',
  };
  const mark=Object.hasOwn(logos,app) ? `<svg aria-hidden="true" viewBox="0 0 24 24">${logos[app].replaceAll("ov-gem","ov-gem-"+(++badgeId))}</svg>` : label.startsWith("同时使用") ? icon("layers") : esc(Array.from(app)[0]);
  return `<span class="ov-badge">${mark}</span>`;
}

export function appList(items, limit=4, precise=false) {
  if(!items?.length) return "<p>暂无前台使用记录</p>";
  const total=items.reduce((sum,a)=>sum+a.seconds,0);
  const rows=items.map(a=>`<div class="ov-rank">${badge(a.label)}<div>
    <div class="ov-heading"><span>${esc(a.label==="Feishu"?"消息与沟通 · 飞书":a.label)}</span><time title="${elapsed(a.seconds)}">${precise||a.seconds<60?elapsed(a.seconds):compact(a.seconds/60)}</time></div>
    <div class="ov-track"><i style="width:${100*a.seconds/total}%;background:${colors[a.bucket]}"></i></div></div></div>`);
  return rows.slice(0,limit).join("")+(rows.length>limit?`<details><summary>展开其余 ${rows.length-limit} 项</summary>${rows.slice(limit).join("")}</details>`:"");
}

const series=[["focus_min","学习与创作",colors.study_input],["distraction_min","分心类",colors.distraction],["neutral_min","其他",colors.neutral],["mixed_min","并行",colors.mixed]];
export function rhythm(hours) {
  const legend=series.map(([,label,color])=>`<span><i style="background:${color}"></i>${label}</span>`).join("");
  return `<div class="ov-heading"><h2>全天节奏</h2><small>分钟 / 小时</small></div>
    <div class="ov-key">${legend}<span><i style="background:#aaa3fd"></i>睡眠</span></div>
    <div class="ov-plot"><div class="ov-scale"><span>60</span><span>30</span><span>0</span></div>
    <div class="ov-columns">${hours.map(h=>`<button type="button" data-hour="${h.hour}" aria-label="${h.label}，查看每小时记录">
      <span class="ov-stack" style="--hour:${h.hour}">${series.map(([key,,color])=>h[key]?`<i style="height:${100*h[key]/60}%;background:${color}"></i>`:"").join("")}</span>
      <span class="ov-sleep"><i style="width:${Math.min(100,100*h.sleep_min/60)}%"></i></span>
      <small>${h.hour%3?"":h.label.slice(0,2)}</small></button>`).join("")}</div></div>
    <div id="ov-detail" aria-live="polite"></div>`;
}
