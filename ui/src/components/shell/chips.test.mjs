import { test } from "node:test";
import assert from "node:assert/strict";
import { computeChips } from "./chips.ts";
import { publishCockpitConn } from "../../lib/freshness.ts";

const down = () => publishCockpitConn({ failCount: 3, lastFetchAt: Date.now() - 60_000 });

test("full outage: alerts request failed and poll failing still shows the connection chip (#967)", () => {
  down();
  assert.deepEqual(computeChips(null, new Error("Failed to fetch")).map((c) => c.key), ["conn"]);
  // alerts that loaded earlier and then failed: the strip must not read as healthy either
  assert.deepEqual(computeChips({}, new Error("Failed to fetch")).map((c) => c.key), ["conn"]);
  publishCockpitConn(null);
});

test("healthy: no chips; alerts failing alone stays quiet in the strip", () => {
  publishCockpitConn({ failCount: 0, lastFetchAt: Date.now() });
  assert.deepEqual(computeChips(null, new Error("404")), []);
  publishCockpitConn(null);
});
