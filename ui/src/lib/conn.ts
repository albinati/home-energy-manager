// When is the live /cockpit/now poll to be treated as dead? Pure (tested with
// `node --test`), shared by Home (pauses the motion) and the connection chip.

/** A hung request is aborted after this (the poll runs every 10 s). */
export const POLL_TIMEOUT_MS = 8_000;
/** One failure plus data this old is already a pause: a hung request fails only
 *  once before the backoff stretches the next attempt. */
export const POLL_STALE_MS = 15_000;

export function pollPaused(failCount: number, lastFetchAt: number | null, nowMs: number): boolean {
  if (failCount >= 2) return true;
  return failCount >= 1 && lastFetchAt != null && nowMs - lastFetchAt >= POLL_STALE_MS;
}
