const VALID_TABS = new Set(["home", "goals", "schedule", "insights", "reviews", "settings"]);
const VALID_INSIGHTS_SUBS = new Set(["overview", "health", "workouts", "screen", "compare", "rules"]);

const TAB_TITLES = {
  home: "今日工作台 · Person Evoke",
  goals: "大目标 · 目标与计划 · Person Evoke",
  schedule: "每日小目标 · 目标与计划 · Person Evoke",
  insights: "专注与健康数据 · Person Evoke",
  reviews: "复盘与笔记 · Person Evoke",
  settings: "系统与设备设置 · Person Evoke",
};

const INSIGHTS_TITLES = {
  overview: "综合分析 · 专注与健康数据 · Person Evoke",
  health: "健康体征 · 专注与健康数据 · Person Evoke",
  workouts: "运动数据 · 专注与健康数据 · Person Evoke",
  screen: "屏幕活动 · 专注与健康数据 · Person Evoke",
  compare: "关联对照 · 专注与健康数据 · Person Evoke",
  rules: "黑白名单规则 · 专注与健康数据 · Person Evoke",
};

export function parseLocation(loc = window.location) {
  const path = (loc.pathname || "/").replace(/\/+$/, "") || "/";
  const params = new URLSearchParams(loc.search || "");
  const parts = path.split("/").filter(Boolean);

  if (parts.length === 0 || parts[0] === "today" || parts[0] === "home") {
    return { tab: "home", sub: null, params };
  }
  const head = parts[0];
  if (head === "insights") {
    const sub = VALID_INSIGHTS_SUBS.has(parts[1]) ? parts[1] : "overview";
    return { tab: "insights", sub, params };
  }
  if (VALID_TABS.has(head)) {
    return { tab: head, sub: parts[1] || null, params };
  }
  return { tab: "home", sub: null, params };
}

export function buildRouteUrl(tab, sub = null, query = null) {
  let path = "/today";
  if (tab === "home") {
    path = "/today";
  } else if (tab === "insights") {
    const s = VALID_INSIGHTS_SUBS.has(sub) ? sub : "overview";
    path = `/insights/${s}`;
  } else if (VALID_TABS.has(tab)) {
    path = `/${tab}`;
  }
  if (query && typeof query === "object") {
    const sp = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) {
      if (v != null && String(v).trim() !== "") sp.set(k, String(v));
    }
    const qs = sp.toString();
    if (qs) path += `?${qs}`;
  }
  return path;
}

export function syncBrowserUrl(tab, sub = null, { replace = false, query = null } = {}) {
  const target = buildRouteUrl(tab, sub, query);
  const current = `${window.location.pathname}${window.location.search}`;
  if (current !== target) {
    const fn = replace ? "replaceState" : "pushState";
    window.history[fn]({ tab, sub }, "", target);
  }
  if (tab === "insights" && sub && INSIGHTS_TITLES[sub]) {
    document.title = INSIGHTS_TITLES[sub];
  } else if (TAB_TITLES[tab]) {
    document.title = TAB_TITLES[tab];
  }
}
