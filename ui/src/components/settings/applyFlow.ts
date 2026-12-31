// What happens after the server accepts a batch. Pure (`node --test`).
//
// The order matters: the page keeps showing the pending (new) values until the
// stored ones have been re-read. Dropping them first showed the old values as
// if nothing had been applied.

export type Pending = Record<string, unknown>;

/** Remove the applied edits, keeping anything changed to something else since. */
export function dropApplied(pending: Pending, applied: Pending): Pending {
  const next = { ...pending };
  for (const [k, v] of Object.entries(applied)) {
    if (k in next && next[k] === v) delete next[k];
  }
  return next;
}

export async function commitApplied(io: {
  applied: Pending;
  /** re-read GET /settings */
  refresh: () => Promise<void>;
  setPending: (update: (prev: Pending) => Pending) => void;
  /** other views of the plan (the day strip) must be re-read too */
  onApplied: () => void;
}): Promise<void> {
  io.onApplied();
  await io.refresh();
  io.setPending((prev) => dropApplied(prev, io.applied));
}
