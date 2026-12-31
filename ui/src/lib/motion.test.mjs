import { test } from "node:test";
import assert from "node:assert/strict";
import { motionPref, reducedMotion, setMotionPref } from "./motion.ts";

const env = (stored, osReduce) => {
  globalThis.localStorage = { getItem: () => stored, setItem: () => {} };
  globalThis.window = { matchMedia: () => ({ matches: osReduce }) };
};

test("default is auto: the OS setting decides", () => {
  env(null, true);
  assert.equal(motionPref(), "auto");
  assert.equal(reducedMotion(), true);
  env(null, false);
  assert.equal(reducedMotion(), false);
  env("garbage", true);
  assert.equal(motionPref(), "auto");
});

test("an explicit stored choice wins over the OS", () => {
  env("on", true);
  assert.equal(reducedMotion(), false);
  env("off", false);
  assert.equal(reducedMotion(), true);
});

test("the Settings control stores the choice and applies it at once", () => {
  const store = new Map();
  const classes = new Set();
  globalThis.localStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) };
  globalThis.window = { matchMedia: () => ({ matches: true }) };
  globalThis.document = { documentElement: { classList: { toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)) } } };
  for (const [pref, reduced] of [["off", true], ["on", false], ["auto", true]]) {
    setMotionPref(pref);
    assert.equal(motionPref(), pref);
    assert.equal(classes.has("hem-reduce-motion"), reduced, pref);
  }
  delete globalThis.document;
});
