import { test } from "node:test";
import assert from "node:assert/strict";
import { commitApplied, dropApplied } from "./applyFlow.ts";

test("only the applied edits are dropped; a newer edit of the same or another key survives", () => {
  assert.deepEqual(dropApplied({ A: 1, B: 2 }, { A: 1 }), { B: 2 });
  assert.deepEqual(dropApplied({ A: 3 }, { A: 1 }), { A: 3 });
});

test("pending is kept until the stored values are re-read, then the plan views reload", async () => {
  let pending = { A: 46 };
  let done;
  const log = [];
  const p = commitApplied({
    applied: { A: 46 },
    refresh: () => new Promise((r) => { done = r; }),
    setPending: (f) => { pending = f(pending); log.push("drop"); },
    onApplied: () => log.push("reload-plan"),
  });
  await Promise.resolve();
  assert.deepEqual(pending, { A: 46 }, "still showing the new value while the GET is in flight");
  pending = { ...pending, B: 1 }; // an edit made meanwhile
  done();
  await p;
  assert.deepEqual(pending, { B: 1 });
  assert.deepEqual(log, ["reload-plan", "drop"]);
});
