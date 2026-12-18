import test from "node:test";
import assert from "node:assert/strict";
import { summarizeDay, taskDay, selectPlan, liveScreen, renderScreenActivity } from "../static/js/views/day.js";

const date = "2026-12-18";
const at = h => date + " " + h + ":00";
const segment = (name, a, b, state = "neutral") => ({
  started_at:at(a), ended_at:at(b), device_name:name, title:"App", state,
});

test("clip before wake, exclude idle, count simultaneous devices only once", () => {
  const result = summarizeDay(date, at("07:30"), [
    segment("phone","07:00","07:40"), segment("desktop","07:35","08:00"),
    segment("desktop","08:00","08:30","idle_or_away"),
  ], [{started_at:at("08:05"), duration_min:10, title:"散步"}]);
  assert.equal(result.total, 1800);
  assert.deepEqual(result.devices.map(d=>d.sec), [1500,600]);
  assert.deepEqual(result.events.map(e=>e.label), ["醒来","App","散步"]);
});

test("missing sleep uses midnight without fabricating wake", () => {
  const result = summarizeDay(date, "", [segment("tablet","00:00","00:10")], []);
  assert.equal(result.total,600);
  assert.equal(result.events[0].label,"App");
  assert.equal(taskDay({scheduled_date:date, scheduled_time:"2026-12-17 09:00"}),date);
});

const plans = [
  {id:2, title:"开发", scheduled_time:at("14:00"), deadline:at("16:30"), planned_minutes:120},
  {id:3, title:"量化看盘", scheduled_time:at("16:45"), deadline:at("18:00")},
  {id:4, title:"英语", scheduled_time:at("19:30"), planned_minutes:45},
];
const local = time => new Date(date + "T" + time);

test("switch at scheduled boundaries, using explicit deadlines before estimates", () => {
  const plan = time => selectPlan(plans, local(time));
  assert.equal(plan("16:29").task.id, 2);
  assert.equal(plan("16:30").label, "下一项计划 · 16:45–18:00");
  assert.equal(plan("16:45").minutes, 75);
  assert.equal(plan("16:53").task.id, 3);
  assert.equal(plan("16:53").minutes, 67);
  assert.equal(plan("18:00").task.id, 4);
  assert.equal(plan("20:15").task, undefined);
});

test("old activity stays in history and manual focus follows the displayed plan", t => {
  const nodes = {};
  globalThis.document = {getElementById: id => nodes[id] ||= {
    querySelector: () => ({}), classList:{toggle(){}},
  }};
  t.after(() => {delete globalThis.document;});
  const activity = {label:"看盘", seconds:1274, last_at:at("16:19"), active:false};
  const wb = {date, top_tasks:plans, workbench_state:"ready", screen_activities:[activity]};
  renderScreenActivity(wb, local("16:53"));
  assert.equal(nodes["wb-hero-task-title"].textContent, "量化看盘");
  assert.equal(nodes["focus-title"].value, "量化看盘");
  assert.equal(nodes["activity-duration"].textContent, "1 小时 7 分钟");
  assert.match(nodes["detected-activities"].innerHTML, /上次 16:19/);
  renderScreenActivity(wb, local("18:00"));
  assert.equal(nodes["focus-title"].value, "英语");
  assert.equal(nodes["activity-when"].textContent, "距计划开始");
});

test("live screen uses the latest title and clears private or stale details", () => {
  const now = local("17:17").getTime();
  const cur = {app_name:"Chrome", display_label:"Chrome · example.com", updated_at:at("17:17"),
    tab_title:"行情", window_title:"浏览器", tab_url:"https://example.com/private"};
  assert.deepEqual(liveScreen(cur, now), ["Chrome · example.com", "行情"]);
  assert.deepEqual(liveScreen({...cur,tab_title:""}, now), ["Chrome · example.com", "浏览器"]);
  assert.deepEqual(liveScreen({...cur,status:"idle"}, now), ["电脑空闲", ""]);
  assert.deepEqual(liveScreen({...cur,screen_locked:true}, now), ["已锁屏", ""]);
  assert.deepEqual(liveScreen(cur, now+46000), ["等待电脑更新", ""]);
  assert.deepEqual(liveScreen({}, now), ["等待电脑更新", ""]);
});
