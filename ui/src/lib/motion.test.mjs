import { test } from "node:test";
import assert from "node:assert/strict";
import { motionPref, reducedMotion } from "./motion.ts";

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
