import { test } from "node:test";
import assert from "node:assert/strict";
import { POLL_TIMEOUT_MS, POLL_STALE_MS, pollPaused } from "./conn.ts";
import { getCockpitNow } from "./endpoints.ts";

test("paused after two failures, or one failure on old data", () => {
  const now = 100_000;
  assert.equal(pollPaused(0, now - 60_000, now), false, "no failure: a hidden tab is not an outage");
  assert.equal(pollPaused(1, now - 10_000, now), false, "one blip");
  assert.equal(pollPaused(1, now - POLL_STALE_MS, now), true);
  assert.equal(pollPaused(2, now - 1_000, now), true);
  assert.equal(pollPaused(1, null, now), false);
});

test("a hung request is aborted, so the pause comes within a bounded time", async () => {
  // a single hang already lands past the stale threshold (10 s interval + timeout)
  assert.ok(10_000 + POLL_TIMEOUT_MS >= POLL_STALE_MS);
  const realTimeout = AbortSignal.timeout.bind(AbortSignal);
  const realFetch = globalThis.fetch;
  const asked = [];
  AbortSignal.timeout = (ms) => { asked.push(ms); return realTimeout(20); };
  globalThis.fetch = (_url, init) => new Promise((_res, rej) => {
    const keepAlive = setTimeout(() => rej(new Error("never aborted")), 2_000);
    init.signal.addEventListener("abort", () => { clearTimeout(keepAlive); rej(init.signal.reason); });
  });
  try {
    await assert.rejects(getCockpitNow(), { name: "TimeoutError" });
    assert.deepEqual(asked, [POLL_TIMEOUT_MS]);
  } finally {
    AbortSignal.timeout = realTimeout;
    globalThis.fetch = realFetch;
  }
});
