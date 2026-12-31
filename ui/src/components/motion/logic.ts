// Pure logic for the motion primitives (#963). No DOM, no Preact: tested with
// `node --test`. Every script-driven motion takes `reduced` and jumps to the
// end state when it is true.

// ---------------------------------------------------------------- flow tracks
/** Below this the flow is "not flowing" (same dead band as the Agora pills). */
export const FLOW_DEAD_KW = 0.05;
export const FLOW_MIN_S = 0.45;
export const FLOW_MAX_S = 2.4;

/** Seconds for one dot spacing: faster with more power, clamped. null = still. */
export function flowDurationS(kw: number | null | undefined): number | null {
  if (kw == null || !Number.isFinite(kw) || Math.abs(kw) < FLOW_DEAD_KW) return null;
  return Math.max(FLOW_MIN_S, Math.min(FLOW_MAX_S, 1.6 / Math.abs(kw)));
}

/** playbackRate for a track whose CSS duration is FLOW_BASE_S (--dur-flow). */
export const FLOW_BASE_S = 1;
export function flowRate(kw: number | null | undefined): number | null {
  const s = flowDurationS(kw);
  return s == null ? null : FLOW_BASE_S / s;
}

// --------------------------------------------------------------------- gauges
/** Position of `v` on a min..max scale, 0..100 (clamped); null when unknown. */
export function gaugePct(v: number | null | undefined, min: number, max: number): number | null {
  if (v == null || !Number.isFinite(v) || !(max > min)) return null;
  return Math.max(0, Math.min(100, ((v - min) / (max - min)) * 100));
}

export interface ComfortMeter {
  /** the plan's comfort band (its exact floor and ceiling), % of the meter */
  bandStart: number;
  bandEnd: number;
  /** the same band widened by the tolerance, drawn as a fainter edge */
  tolStart: number;
  tolEnd: number;
  /** current temperature, % of the meter */
  pos: number;
}
const METER_PAD_C = 2;

/** Meter around the comfort band [floor, ceiling]. No floor or no reading: no
 *  meter. No ceiling: the band is open to the top of the scale. `tolerance`
 *  is what the comfort word forgives: it sizes the fainter edge. */
export function comfortMeter(
  temp: number | null | undefined, floor: number | null | undefined, ceiling: number | null | undefined,
  tolerance = 0,
): ComfortMeter | null {
  if (temp == null || floor == null || !Number.isFinite(temp) || !Number.isFinite(floor)) return null;
  const ceil = ceiling != null && Number.isFinite(ceiling) && ceiling > floor ? ceiling : null;
  const min = Math.min(floor - METER_PAD_C, temp);
  const max = Math.max((ceil ?? floor + METER_PAD_C) + METER_PAD_C, temp);
  return {
    bandStart: gaugePct(floor, min, max) as number,
    bandEnd: ceil != null ? (gaugePct(ceil, min, max) as number) : 100,
    tolStart: gaugePct(floor - tolerance, min, max) as number,
    tolEnd: ceil != null ? (gaugePct(ceil + tolerance, min, max) as number) : 100,
    pos: gaugePct(temp, min, max) as number,
  };
}

// --------------------------------------------------------------------- settle
export type SettlePlan = "keep" | "set" | "tween";

/** What a focal number does when a poll lands. Unchanged text: nothing. First
 *  value or one that disappears: shown at once (never counts up from zero). */
export function settlePlan(
  prev: number | null, next: number | null, format: (v: number) => string, reduced: boolean,
): SettlePlan {
  if (next == null) return prev == null ? "keep" : "set";
  if (prev == null) return "set";
  if (format(prev) === format(next)) return "keep";
  return reduced ? "set" : "tween";
}

/** CSS cubic-bezier(x1,y1,x2,y2) as a function of time 0..1. */
export function cubicBezier(x1: number, y1: number, x2: number, y2: number): (t: number) => number {
  const axis = (a: number, b: number, u: number) =>
    3 * a * u * (1 - u) * (1 - u) + 3 * b * u * u * (1 - u) + u * u * u;
  return (t) => {
    if (t <= 0) return 0;
    if (t >= 1) return 1;
    let lo = 0, hi = 1;
    for (let i = 0; i < 20; i++) {
      const mid = (lo + hi) / 2;
      if (axis(x1, x2, mid) < t) lo = mid; else hi = mid;
    }
    return axis(y1, y2, (lo + hi) / 2);
  };
}

/** --ease-entrance: monotonic, ends at 1 and never passes it. */
export const settleEase = cubicBezier(0.22, 1, 0.36, 1);

/** Value at progress p (0..1) of a settle from `from` to `to`. Never outside
 *  [from, to]: a figure that was not measured is never shown. */
export function tweenValue(from: number, to: number, p: number, ease: (t: number) => number): number {
  if (p >= 1) return to;
  return from + (to - from) * Math.max(0, Math.min(1, ease(p)));
}

/** A CSS duration token ("700ms", "0.7s") in ms; `fallback` when unreadable. */
export function parseDurationMs(css: string, fallback: number): number {
  const m = /^\s*([\d.]+)(ms|s)\s*$/.exec(css);
  return m ? Number(m[1]) * (m[2] === "s" ? 1000 : 1) : fallback;
}
