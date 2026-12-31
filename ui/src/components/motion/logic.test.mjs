import { test } from "node:test";
import assert from "node:assert/strict";
import {
  FLOW_MAX_S, FLOW_MIN_S, comfortMeter, cubicBezier, flowDurationS, gaugePct,
  parseDurationMs, settlePlan, tweenValue,
} from "./logic.ts";

const one = (v) => v.toFixed(1);

test("flow speed follows kW, clamped, still at ~0 and unknown", () => {
  assert.equal(flowDurationS(0), null);
  assert.equal(flowDurationS(0.04), null);
  assert.equal(flowDurationS(null), null);
  assert.equal(flowDurationS(Number.NaN), null);
  assert.equal(flowDurationS(0.1), FLOW_MAX_S);
  assert.equal(flowDurationS(20), FLOW_MIN_S);
  assert.equal(flowDurationS(1.6), 1);
  assert.equal(flowDurationS(-1.6), 1);
  assert.ok(flowDurationS(2) < flowDurationS(1));
});

test("gauge position is clamped and unknown stays unknown", () => {
  assert.equal(gaugePct(45, 30, 60), 50);
  assert.equal(gaugePct(10, 30, 60), 0);
  assert.equal(gaugePct(99, 30, 60), 100);
  assert.equal(gaugePct(null, 30, 60), null);
  assert.equal(gaugePct(1, 5, 5), null);
});

test("comfort meter: band from floor/ceiling, open top without ceiling, hidden without floor", () => {
  assert.deepEqual(comfortMeter(20.5, 20, 21), { bandStart: 40, bandEnd: 60, pos: 50 });
  assert.equal(comfortMeter(21, 20, null).bandEnd, 100);
  assert.equal(comfortMeter(12, 20, 23).pos, 0);
  assert.equal(comfortMeter(30, 20, 23).pos, 100);
  assert.equal(comfortMeter(21, null, 23), null);
  assert.equal(comfortMeter(null, 20, 23), null);
});

test("settle: never from nothing, never on an unchanged figure, never when reduced", () => {
  assert.equal(settlePlan(null, 5, one, false), "set");
  assert.equal(settlePlan(null, null, one, false), "keep");
  assert.equal(settlePlan(5, null, one, false), "set");
  assert.equal(settlePlan(5, 5, one, false), "keep");
  assert.equal(settlePlan(5, 5.01, one, false), "keep");
  assert.equal(settlePlan(5, 6, one, false), "tween");
  assert.equal(settlePlan(5, 6, one, true), "set");
});

test("tween starts at the previous value, overshoots slightly and ends exactly", () => {
  const ease = cubicBezier(0.34, 1.3, 0.64, 1);
  assert.equal(tweenValue(10, 20, 0, ease), 10);
  assert.equal(tweenValue(10, 20, 1, ease), 20);
  const peak = Math.max(...Array.from({ length: 101 }, (_, i) => ease(i / 100)));
  assert.ok(peak > 1 && peak < 1.1, `peak ${peak}`);
  assert.ok(Math.abs(cubicBezier(0, 0, 1, 1)(0.3) - 0.3) < 1e-4);
});

test("duration token parsing", () => {
  assert.equal(parseDurationMs(" 700ms", 1), 700);
  assert.equal(parseDurationMs("0.7s", 1), 700);
  assert.equal(parseDurationMs("", 700), 700);
});
