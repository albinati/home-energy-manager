import { test } from "node:test";
import assert from "node:assert/strict";
import { FIRST_TIMEOUT_MS, SETTINGS_TIMEOUT_MS, POLL_TIMEOUT_MS, POLL_STALE_MS, pollPaused } from "./conn.ts";
import { cockpitPoller, getCockpitNow, getSettings } from "./endpoints.ts";
import { commitApplied } from "../components/settings/applyFlow.ts";
import { getJson, hemFetch, postJson } from "./api.ts";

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
    await assert.rejects(getCockpitNow(), { message: "o servidor demorou demais para responder" });
    assert.deepEqual(asked, [POLL_TIMEOUT_MS]);
  } finally {
    AbortSignal.timeout = realTimeout;
    globalThis.fetch = realFetch;
  }
});

test("patient until the page has data, 8 s after that", async () => {
  const realTimeout = AbortSignal.timeout.bind(AbortSignal);
  const realFetch = globalThis.fetch;
  const asked = [];
  let ok = false;
  AbortSignal.timeout = (ms) => { asked.push(ms); return realTimeout(5_000); };
  globalThis.fetch = async () => (ok
    ? { ok: true, json: async () => ({}) }
    : { ok: false, status: 503, statusText: "x", text: async () => "" });
  try {
    const poll = cockpitPoller();
    await assert.rejects(poll());
    ok = true;
    await poll();
    await poll();
    assert.deepEqual(asked, [FIRST_TIMEOUT_MS, FIRST_TIMEOUT_MS, POLL_TIMEOUT_MS]);
  } finally {
    AbortSignal.timeout = realTimeout;
    globalThis.fetch = realFetch;
  }
});

/** fetch stub whose requests are answered by hand. */
function manualFetch() {
  const calls = [];
  globalThis.fetch = (url, init) => new Promise((resolve, reject) => {
    const ok = (body) => resolve({ ok: true, json: async () => body });
    const fail = (status) => resolve({ ok: false, status, statusText: "x", text: async () => "" });
    init?.signal?.addEventListener("abort", () => reject(init.signal.reason));
    calls.push({ url, method: init?.method ?? "GET", ok, fail });
  });
  return calls;
}

for (const [name, write] of [
  ["postJson", () => postJson("/w", {})],
  ["hemFetch PUT", () => hemFetch("/w", { method: "PUT" })],
  ["hemFetch DELETE", () => hemFetch("/w", { method: "DELETE" })],
]) {
  test(`after a successful ${name}, an in-flight GET is not reused`, async () => {
    const realFetch = globalThis.fetch;
    const calls = manualFetch();
    try {
      const stale = getJson("/state");
      const w = write();
      calls[1].ok({});
      await w;
      const fresh = getJson("/state");
      assert.equal(calls.length, 3, "a new request, not the one from before the write");
      calls[2].ok({ v: "new" });
      assert.deepEqual(await fresh, { v: "new" });
      // the late old answer must not evict or replace anything
      const again = getJson("/state");
      calls[0].ok({ v: "old" });
      await stale;
      calls[3].ok({ v: "newer" });
      assert.deepEqual(await again, { v: "newer" });
    } finally {
      globalThis.fetch = realFetch;
    }
  });
}

test("a failed write keeps the in-flight GET (nothing changed)", async () => {
  const realFetch = globalThis.fetch;
  const calls = manualFetch();
  try {
    const first = getJson("/state2");
    const w = postJson("/w", {});
    calls[1].fail(500);
    await assert.rejects(w);
    const second = getJson("/state2");
    assert.equal(calls.length, 2);
    calls[0].ok({ v: 1 });
    assert.deepEqual(await second, await first);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("a hung /settings re-read after apply ends, and the apply flow finishes", async () => {
  const realTimeout = AbortSignal.timeout.bind(AbortSignal);
  const realFetch = globalThis.fetch;
  const asked = [];
  AbortSignal.timeout = (ms) => { asked.push(ms); return realTimeout(20); };
  manualFetch(); // never answered
  const keepAlive = setTimeout(() => {}, 2_000);
  try {
    let pending = { A: 1 };
    let error = null;
    await commitApplied({
      applied: { A: 1 },
      // as useFetch.refresh does: record the error, resolve
      refresh: () => getSettings().then(() => {}, (e) => { error = e; }),
      setPending: (f) => { pending = f(pending); },
      onApplied: () => {},
    });
    assert.deepEqual(asked, [SETTINGS_TIMEOUT_MS]);
    assert.equal(error.message, "o servidor demorou demais para responder");
    assert.deepEqual(pending, {}, "the value is saved server-side: not an unapplied edit");
  } finally {
    clearTimeout(keepAlive);
    AbortSignal.timeout = realTimeout;
    globalThis.fetch = realFetch;
  }
});
