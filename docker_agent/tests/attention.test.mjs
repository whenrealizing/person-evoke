import test from "node:test";
import assert from "node:assert/strict";
import { summary } from "../static/js/views/overviewVisuals.js";
import { patternView } from "../static/js/views/focusPatterns.js";

function overview(minutes, share) {
  const screen = { screen_minutes: minutes, focus_ratio_percent: 100, foreground_share_percent: share };
  return {
    screen, series: [screen], best_hours: [],
    patterns: { blocks: [], interruptions: [], switches: 8, quick_returns: 3 },
  };
}

test("dial shows foreground share including unclassified time", () => {
  const data = overview(100, 12);
  assert.match(summary(data), /12<em>%/);
  assert.doesNotMatch(summary(data), /100<em>%/);
  assert.match(patternView(data), /切换 8 次，其中短暂切出又返回 3 次/);
});

test("missing data is distinct from zero observed study time", () => {
  assert.match(summary(overview(20, 0)), /0<em>%/);
  assert.doesNotMatch(summary(overview(0, null)), /<em>%/);
  assert.doesNotMatch(patternView(overview(0, null)), /切换 8 次/);
});
