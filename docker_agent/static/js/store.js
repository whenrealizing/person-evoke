export const TEMPLATES = {
  workday: "07:30 起床 | 工作日\n09:00 晨会准备 | 工作日\n12:00 午休 | 工作日\n14:00 下午专注 | 工作日\n23:15 准备睡觉 | 每天",
  focus: "09:00 深度工作 1 | 工作日\n10:30 休息喝水 | 工作日\n14:00 深度工作 2 | 工作日\n16:00 站立拉伸 | 工作日",
};

export const MODE_TEXT = {
  once: "仅一次",
  everyday: "每天",
  workday: "工作日",
  holiday: "节假日",
  mon_to_fri: "周一至周五",
  weekend: "周末",
  weekly: "每周",
  monthly: "每月",
  yearly: "每年",
  custom: "自定义",
};

export const STRICT_TEXT = { gentle: "温和", normal: "标准", strict: "严格" };
export const TASK_STATUS_TEXT = { pending: "待完成", active: "专注中", overdue: "已逾期", completed: "已完成" };
export const CAT_TEXT = { focus: "专注学习", distraction: "摸鱼娱乐", neutral: "中性工具" };
export const CAT_CHIP = { focus: "ok", distraction: "err", neutral: "" };

export const EV_LABELS = {
  media_key: "音乐按键",
  music_get: "同步音乐屏",
  notif_open_on_phone: "通知确认",
  notif_dismiss: "划掉通知",
  find_phone: "反向寻电脑",
  weather_request: "请求天气",
  device_state: "手环心跳",
  camera_shutter: "相机快门",
  rpk_message: "小程序交互",
  rpk_installed: "小程序安装完成",
};

export const SEG_STATE_TEXT = {
  focus: "专注",
  distraction: "分心",
  neutral: "中性",
  idle_or_away: "空闲/离开",
  workout: "运动",
  sleep: "睡眠",
};

export const SEG_STATE_CHIP = {
  focus: "ok",
  distraction: "err",
  neutral: "",
  idle_or_away: "warn",
  workout: "ok",
  sleep: "ok",
};

export const DEV_TYPE_ICON = {
  desktop: "💻",
  phone: "📱",
  tablet: "📟",
  wearable: "⌚",
  device: "🔹",
  multi: "⚡",
};

export const SEG_STATE_COLOR = {
  focus: "#10b981",
  distraction: "#f43f5e",
  neutral: "#38bdf8",
  idle_or_away: "rgba(148, 163, 184, 0.25)",
  workout: "#10b981",
  sleep: "#818cf8",
};

export const state = {
  alarms: new Map(),
  reminders: new Map(),
  calendar: new Map(),
  routines: new Map(),
  tasks: new Map(),
  scheduleItems: [],
  scheduleFilter: "all",
  scheduleSummary: {},
  editingSchedule: null,
  rpkApps: [],
  snapshots: [],
  healthMetrics: null,
  chartMetric: "battery_percent",
  chartInstance: null,
  focusPresetMin: 25,
  activeFocus: null,
  editingTaskId: null,
  bandEvents: [],
  sse: null,
  sseOpen: false,
  bridgeOk: false,
  timelineData: null,
  timelineDeviceFilter: "all",
  timelineViewMode: "cluster",
  timelineZoom: "active",
  timelineShowIdle: false,
  devicesList: [],
  devicesMap: new Map(),
  _swimlaneSegMeta: [],
  workbench: null,
  goals: [],
  outputBalance: null,
  reviewBundle: null,
  reviewsList: [],
  notesList: [],
  insightsSubTab: "overview",
  goalsFilter: "all",
  sleepFocusChart: null,
};
