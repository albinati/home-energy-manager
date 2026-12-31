import { test } from "node:test";
import assert from "node:assert/strict";
import {
  FLOW_MAX_S, FLOW_MIN_S, comfortMeter, cubicBezier, flowDurationS, flowRate, gaugePct,
  parseDurationMs, settleEase, settlePlan, tweenValue,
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
  assert.deepEqual(comfortMeter(20.5, 20, 21), { bandStart: 40, bandEnd: 60, tolStart: 40, tolEnd: 60, pos: 50 });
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

test("tween starts at the previous value and never leaves [from, to]", () => {
  assert.equal(tweenValue(10, 20, 0, settleEase), 10);
  assert.equal(tweenValue(10, 20, 1, settleEase), 20);
  const overshooting = cubicBezier(0.34, 1.3, 0.64, 1);
  for (const ease of [settleEase, overshooting]) {
    for (const [a, b] of [[21.2, 22.9], [90, 100], [1.3, 0], [-2, 3]]) {
      for (let i = 0; i <= 200; i++) {
        const v = tweenValue(a, b, i / 200, ease);
        assert.ok(v >= Math.min(a, b) && v <= Math.max(a, b), `${a}->${b} gave ${v}`);
      }
    }
  }
  assert.ok(Math.abs(cubicBezier(0, 0, 1, 1)(0.3) - 0.3) < 1e-4);
});

test("flow playbackRate is the inverse of the clamped duration", () => {
  assert.equal(flowRate(0), null);
  assert.equal(flowRate(1.6), 1);
  assert.equal(flowRate(20), 1 / FLOW_MIN_S);
  assert.equal(flowRate(0.1), 1 / FLOW_MAX_S);
});

test("comfort meter band includes what the comfort word forgives", () => {
  for (const t of [19.7, 21.3]) {
    const m = comfortMeter(t, 20, 21, 0.3);
    assert.ok(m.pos >= m.tolStart - 1e-9 && m.pos <= m.tolEnd + 1e-9, `${t}`);
  }
  assert.ok(comfortMeter(19.6, 20, 21, 0.3).pos < comfortMeter(19.6, 20, 21, 0.3).tolStart);
  // the solid band is exactly the plan's floor and ceiling; the tolerance is outside it
  const m = comfortMeter(20.5, 20, 21, 0.3);
  const exact = comfortMeter(20.5, 20, 21);
  assert.equal(m.bandStart, exact.bandStart);
  assert.equal(m.bandEnd, exact.bandEnd);
  assert.ok(m.tolStart < m.bandStart && m.tolEnd > m.bandEnd);
});

test("duration token parsing", () => {
  assert.equal(parseDurationMs(" 700ms", 1), 700);
  assert.equal(parseDurationMs("0.7s", 1), 700);
  assert.equal(parseDurationMs("", 700), 700);
});
