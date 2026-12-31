import { test } from "node:test";
import assert from "node:assert/strict";
import { boostLine, commandedTarget, dayStrip, morningCopy, stripAlt, stripTicks, tariffLane, validateMorning } from "./morning.ts";

const ok = { target: 47, start: 4, end: 7 };
const tz = "Europe/London";
const date = "2026-10-07"; // BST, UTC+1
const at = (h, d = "07") => `2026-10-${d}T${String(h).padStart(2, "0")}:00:00Z`;
const row = (kind, from, to, target) => ({ kind, start_utc: from, end_utc: to, tank_target_c: target });
// the server's plan with the morning warm-up on: setback split around it
const plan = [
  row("setback", at(15, "06"), at(3), 37),
  row("warmup", at(3), at(6), 47),
  row("setback", at(6), at(12), 37),
  row("warmup", at(12), at(15), 47),
  row("setback", at(15), at(12, "08"), 37),
];
const flat = (segs) => segs.map((s) => [s.from / 60, s.to / 60, s.target, s.source]);

test("validation mirrors the server: 0 or 40..50, start before end, hour ranges", () => {
  assert.equal(validateMorning(ok), null);
  assert.equal(validateMorning({ ...ok, target: 0 }), null);
  assert.equal(validateMorning({ ...ok, target: 40 }), null);
  assert.equal(validateMorning({ ...ok, target: 50 }), null);
  for (const target of [39, 50.5, 1, -1, Number.NaN]) assert.match(validateMorning({ ...ok, target }), /40 a 50/);
  assert.match(validateMorning({ ...ok, start: 7, end: 7 }), /antes do fim/);
  assert.match(validateMorning({ ...ok, start: 8, end: 7 }), /antes do fim/);
  assert.match(validateMorning({ target: 0, start: 8, end: 7 }), /antes do fim/, "checked even when off");
  assert.ok(validateMorning({ ...ok, start: 12, end: 13 }));
  assert.ok(validateMorning({ ...ok, end: 13 }));
});

test("strip: morning from the settings, the rest from the plan rows, in local time", () => {
  assert.deepEqual(flat(dayStrip({ date, tz, windows: plan, morning: ok })), [
    [0, 4, 37, "setback"], [4, 7, 47, "settings"], [7, 13, 37, "setback"],
    [13, 16, 47, "warmup"], [16, 24, 37, "setback"],
  ]);
  // a pending edit moves only the morning; the plan's own morning row is ignored
  assert.deepEqual(flat(dayStrip({ date, tz, windows: plan, morning: { target: 44, start: 5, end: 6 } })).slice(0, 3),
    [[0, 5, 37, "setback"], [5, 6, 44, "settings"], [6, 13, 37, "setback"]]);
});

test("strip: switched off, the split setback is one again", () => {
  assert.deepEqual(flat(dayStrip({ date, tz, windows: plan, morning: null })),
    [[0, 13, 37, "setback"], [13, 16, 47, "warmup"], [16, 24, 37, "setback"]]);
  assert.deepEqual(flat(dayStrip({ date, tz, windows: plan, morning: { ...ok, target: 0 } }))[0], [0, 13, 37, "setback"]);
});

test("strip: nothing is invented", () => {
  assert.deepEqual(dayStrip({ date, tz, windows: [], morning: null }), []);
  assert.deepEqual(flat(dayStrip({ date, tz, windows: null, morning: ok })), [[4, 7, 47, "settings"]]);
  // a hole in the plan stays a hole
  assert.deepEqual(flat(dayStrip({ date, tz, windows: [row("warmup", at(12), at(15), 47)], morning: null })),
    [[13, 16, 47, "warmup"]]);
  assert.deepEqual(dayStrip({ date, tz, windows: [row("setback", at(1), at(2), null)], morning: null }), []);
});

test("strip: an invalid window is not drawn; a boost wins over what it covers", () => {
  assert.ok(!dayStrip({ date, tz, windows: plan, morning: { target: 47, start: 8, end: 7 } }).some((s) => s.source === "settings"));
  const boosted = dayStrip({ date, tz, windows: [...plan, row("boost", at(13), at(14), 60)], morning: null });
  assert.deepEqual(flat(boosted).slice(1, 4), [[13, 14, 47, "warmup"], [14, 15, 60, "boost"], [15, 16, 47, "warmup"]]);
});

test("strip text, ticks and tariff lane", () => {
  const segs = dayStrip({ date, tz, windows: plan, morning: ok });
  assert.match(stripAlt(segs), /47 °C das 04:00 às 07:00/);
  assert.match(stripAlt([]), /sem dados/);
  assert.deepEqual(stripTicks(segs).map((m) => m / 60), [0, 4, 7, 13, 16, 24]);
  assert.deepEqual(tariffLane([{ key: "band_cheap", start_utc: at(3), end_utc: at(6) }], date, tz),
    [{ from: 240, to: 420, key: "band_cheap" }]);
});

test("copy keeps the #961 promise: a band below the target, and nothing inside it", () => {
  const c = morningCopy(ok, 6);
  assert.match(c, /entre uns 41 e 47 °C/);
  assert.match(c, /não faz nada/);
  assert.match(c, /Das 04:00 às 07:00/);
});

test("whole degrees, rounded as the server rounds (half to even)", () => {
  assert.deepEqual([46.4, 46.5, 47.5, 46.6, 49.5].map(commandedTarget), [46, 46, 48, 47, 50]);
  const m = { target: 46.5, start: 4, end: 7 };
  assert.match(morningCopy(m, 6), /é 46 °C\..*entre uns 40 e 46 °C/);
  assert.equal(dayStrip({ date, tz, windows: null, morning: m })[0].target, 46);
});

test("an active banho extra is said out loud; none otherwise", () => {
  const st = { active: true, boost_target_c: 50, until_utc: "2026-10-07T17:30:00Z" };
  const before = Date.parse("2026-10-07T17:00:00Z");
  assert.match(boostLine(st, tz, before), /meta 50 °C até 18:30.*suspensas/);
  assert.equal(boostLine(st, tz, Date.parse(st.until_utc)), null, "ended");
  assert.equal(boostLine({ ...st, active: false }, tz, before), null);
  assert.equal(boostLine(null, tz, before), null);
});
