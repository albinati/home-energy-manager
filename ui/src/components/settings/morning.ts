// Pure logic of the "Água quente de manhã" card (#964): validation that mirrors
// the server, and the day strip model. No DOM, no Preact (`node --test`).
import type { PlanFrontsTariffWindow, TankPlanWindow } from "../../lib/types";

export const WARMUP_TARGET_KEY = "DHW_MORNING_WARMUP_TARGET_C";
export const WARMUP_START_KEY = "DHW_MORNING_WARMUP_START_HOUR_LOCAL";
export const WARMUP_END_KEY = "DHW_MORNING_WARMUP_END_HOUR_LOCAL";
export const MORNING_KEYS = [WARMUP_TARGET_KEY, WARMUP_START_KEY, WARMUP_END_KEY];

export const TARGET_MIN_C = 40;
export const TARGET_MAX_C = 50;
export const START_RANGE = { min: 0, max: 11 };
export const END_RANGE = { min: 1, max: 12 };

export interface Morning { target: number; start: number; end: number }

/** Same rules as src/runtime_settings.py: 0 (off) or 40..50; start 0..11,
 *  end 1..12, start < end. The window is checked even when off, as the server
 *  does. null = valid. */
export function validateMorning({ target, start, end }: Morning): string | null {
  if (!(target === 0 || (target >= TARGET_MIN_C && target <= TARGET_MAX_C))) {
    return `Use 0 (desligado) ou de ${TARGET_MIN_C} a ${TARGET_MAX_C} °C.`;
  }
  if (!Number.isInteger(start) || start < START_RANGE.min || start > START_RANGE.max) {
    return "O início vai de 0h a 11h.";
  }
  if (!Number.isInteger(end) || end < END_RANGE.min || end > END_RANGE.max) {
    return "O fim vai de 1h a 12h.";
  }
  if (start >= end) return "O início precisa ser antes do fim.";
  return null;
}

/** The server commands `int(round(target))` (src/dhw_policy.py). Python rounds
 *  halves to even (46.5 -> 46), so this does too: show what will be commanded. */
export function commandedTarget(c: number): number {
  const r = Math.round(c);
  return r - c === 0.5 && r % 2 !== 0 ? r - 1 : r;
}

/** An active "banho extra" (/dhw/boost) suspends the plan's tank targets. */
export function boostLine(
  st: { active: boolean; boost_target_c: number | null; until_utc: string | null } | null | undefined,
  tz: string,
  nowMs: number,
): string | null {
  // the status is not polled, so an ended boost may still say "active"
  if (!st?.active || (st.until_utc && Date.parse(st.until_utc) <= nowMs)) return null;
  const until = st.until_utc ? localStamp(st.until_utc, tz) : null;
  const meta = st.boost_target_c != null ? `: meta ${deg(st.boost_target_c)} °C` : "";
  return `Banho extra ativo${meta}${until ? ` até ${minuteLabel(until.min)}` : ""}. As metas do plano acima ficam suspensas até ${until ? "lá" : "ele acabar"}.`;
}

export const hourLabel = (h: number): string => `${String(h).padStart(2, "0")}:00`;

// ------------------------------------------------------------------ day strip

export type StripSource = "settings" | "setback" | "warmup" | "boost" | "legionella";

export interface StripSegment {
  /** local minutes of the day, 0..1440 */
  from: number;
  to: number;
  target: number;
  source: StripSource;
}

const DAY = 1440;

/** Local calendar date and minute of an ISO instant in `tz`. */
export function localStamp(iso: string, tz: string): { date: string; min: number } | null {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: tz, year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(d);
  const get = (t: string) => parts.find((p) => p.type === t)?.value ?? "";
  return { date: `${get("year")}-${get("month")}-${get("day")}`, min: Number(get("hour")) * 60 + Number(get("minute")) };
}

/** An instant as a minute of the local day `date`, clamped to 0..1440. */
function minuteOf(iso: string, date: string, tz: string): number | null {
  const s = localStamp(iso, tz);
  if (!s) return null;
  if (s.date < date) return 0;
  if (s.date > date) return DAY;
  return s.min;
}

/** Lay `seg` over `segs`, cutting whatever it covers. */
function paint(segs: StripSegment[], seg: StripSegment): StripSegment[] {
  const out: StripSegment[] = [];
  for (const s of segs) {
    if (s.to <= seg.from || s.from >= seg.to) { out.push(s); continue; }
    if (s.from < seg.from) out.push({ ...s, to: seg.from });
    if (s.to > seg.to) out.push({ ...s, from: seg.to });
  }
  out.push(seg);
  return out.sort((a, b) => a.from - b.from);
}

// Later entries win where rows overlap.
const PAINT_ORDER: StripSource[] = ["setback", "warmup", "boost", "legionella"];

/**
 * The commanded tank target across local day `date`:
 *  - the plan's programmed rows (/plan/fronts `tank.windows`), except its
 *    morning warm-up row, which the settings replace (edits show at once);
 *  - the morning window from the three settings, when `morning` is given.
 * Time nothing is known about is left out, never filled with a guess. The one
 * exception is structural: the plan splits one setback around the morning row,
 * so equal setbacks on both sides of the removed row are joined again.
 */
export function dayStrip(input: {
  date: string;
  tz: string;
  windows: TankPlanWindow[] | null | undefined;
  morning: Morning | null;
}): StripSegment[] {
  const { date, tz, morning } = input;
  const rows: StripSegment[] = [];
  let morningRow: { from: number; to: number } | null = null;
  for (const w of input.windows ?? []) {
    const from = minuteOf(w.start_utc, date, tz);
    const to = minuteOf(w.end_utc, date, tz);
    if (from == null || to == null || to <= from || w.tank_target_c == null) continue;
    if (w.kind === "warmup" && from < 12 * 60 && to <= 12 * 60) { morningRow = { from, to }; continue; }
    rows.push({ from, to, target: w.tank_target_c, source: w.kind });
  }
  rows.sort((a, b) => PAINT_ORDER.indexOf(a.source) - PAINT_ORDER.indexOf(b.source));
  let segs = rows.reduce(paint, [] as StripSegment[]);
  if (morningRow) {
    const gap = morningRow;
    const before = segs.find((s) => s.to === gap.from);
    const after = segs.find((s) => s.from === gap.to);
    if (before?.source === "setback" && after?.source === "setback" && before.target === after.target) {
      segs = paint(segs, { from: gap.from, to: gap.to, target: before.target, source: "setback" });
    }
  }
  if (morning && morning.target > 0 && validateMorning(morning) == null) {
    segs = paint(segs, {
      from: morning.start * 60, to: morning.end * 60, target: commandedTarget(morning.target), source: "settings",
    });
  }
  // join neighbours that say the same thing
  return segs.reduce<StripSegment[]>((out, s) => {
    const last = out[out.length - 1];
    if (last && last.to === s.from && last.target === s.target && last.source === s.source) last.to = s.to;
    else out.push({ ...s });
    return out;
  }, []);
}

/** Cosy band under the strip, from /plan/fronts `tariff.windows`. */
export function tariffLane(
  windows: PlanFrontsTariffWindow[] | null | undefined, date: string, tz: string,
): { from: number; to: number; key: string }[] {
  const out: { from: number; to: number; key: string }[] = [];
  for (const w of windows ?? []) {
    const from = minuteOf(w.start_utc, date, tz);
    const to = minuteOf(w.end_utc, date, tz);
    if (from != null && to != null && to > from) out.push({ from, to, key: w.key });
  }
  return out;
}

export const minuteLabel = (m: number): string =>
  `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;

const deg = (n: number) => String(Math.round(n * 10) / 10).replace(".", ",");

/** Screen-reader sentence for the strip. */
export function stripAlt(segs: StripSegment[]): string {
  if (segs.length === 0) return "Meta do tanque ao longo do dia: sem dados.";
  return `Meta do tanque ao longo do dia: ${segs.map((s) =>
    `${deg(s.target)} °C das ${minuteLabel(s.from)} às ${minuteLabel(s.to)}`).join(", ")}.`;
}

/** Hour marks: every change of the strip, dropping those closer than 2 h. */
export function stripTicks(segs: StripSegment[]): number[] {
  const all = [...new Set([0, ...segs.flatMap((s) => [s.from, s.to]), DAY])].sort((a, b) => a - b);
  const out: number[] = [];
  for (const m of all) {
    if (m !== DAY && DAY - m < 120) continue;
    if (out.length && m - out[out.length - 1] < 120) continue;
    out.push(m);
  }
  return out;
}

/** What to expect in the morning, in the #961 copy's terms: the pump only
 *  reheats past its differential, so the tank wakes between target − diff and
 *  target, and nothing happens if it is already inside that band. */
export function morningCopy(m: Morning, differentialC: number): string {
  const target = commandedTarget(m.target);
  const low = target - differentialC;
  return `Das ${hourLabel(m.start)} às ${hourLabel(m.end)} a meta do tanque é ${deg(target)} °C. `
    + `O tanque pode amanhecer até uns ${deg(differentialC)} °C abaixo da meta, porque a bomba só volta a aquecer quando a diferença passa disso: `
    + `entre uns ${deg(low)} e ${deg(target)} °C. Se ele já estiver dentro dessa faixa, não faz nada.`;
}
