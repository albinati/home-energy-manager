import { test } from "node:test";
import assert from "node:assert/strict";
import { computeChips } from "./chips.ts";
import { publishCockpitConn } from "../../lib/freshness.ts";

const down = () => publishCockpitConn({ failCount: 3, lastFetchAt: Date.now() - 60_000 });

const keys = (data, error) => computeChips(data, error).map((c) => c.key);
const failed = new Error("503");
const lp = { lp: { failures_24h: 2 } };

test("full outage: alerts request failed and poll failing still shows the connection chip (#967)", () => {
  down();
  assert.deepEqual(keys(null, failed), ["alerts-unavailable", "conn"]);
  assert.deepEqual(keys({}, failed), ["alerts-unavailable", "conn"]);
  publishCockpitConn(null);
});

test("alerts alone failing keeps the known alerts and says the status is unavailable", () => {
  publishCockpitConn({ failCount: 0, lastFetchAt: Date.now() });
  assert.deepEqual(keys(lp, null), ["lp"]);
  assert.deepEqual(keys(lp, failed), ["alerts-unavailable", "lp"]);
  assert.deepEqual(keys(null, failed), ["alerts-unavailable"]);
  assert.deepEqual(keys({}, null), []);
  publishCockpitConn(null);
});
