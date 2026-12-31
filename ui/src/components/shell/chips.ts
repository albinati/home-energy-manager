// Alert chips from /status/alerts plus the live-poll connection / freshness cues.
// No DOM, no Preact components: tested with `node --test` (chips.test.mjs).
import { cockpitFreshness, cockpitFreshnessAt, cockpitConn, ageMs, agoLabel } from "../../lib/freshness.ts";
import { pollPaused } from "../../lib/conn.ts";
import type { StatusAlertsResponse } from "../../lib/types";

export interface Chip {
  key: string;
  tone: "bad" | "warn";
  label: string;
  detail?: string;
}

// The severe[] entries come straight from the audit's params JSON, so the
// shape is loose. Defensively pull a slot time + planned→actual kinds when
// present, otherwise fall back to a compact JSON — never crash the strip.
function formatSevereSlots(severe: Array<Record<string, unknown>>): string {
  const str = (v: unknown) => (v == null ? undefined : String(v));
  const timeOf = (s: Record<string, unknown>) => {
    const t = str(s.slot_time_utc ?? s.slot ?? s.slot_utc ?? s.t);
    if (!t) return undefined;
    // Show HH:MM when it parses as a timestamp; else the raw token.
    const ms = Date.parse(t);
    return Number.isFinite(ms)
      ? new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false })
      : t;
  };
  return severe
    .slice(0, 5)
    .map((s) => {
      const when = timeOf(s);
      const planned = str(s.planned ?? s.lp_kind ?? s.expected);
      const actual = str(s.actual ?? s.dispatched_kind ?? s.got);
      const kinds = planned || actual ? `${planned ?? "?"}→${actual ?? "absent"}` : undefined;
      if (when && kinds) return `${when} ${kinds}`;
      if (when) return when;
      if (kinds) return kinds;
      try { return JSON.stringify(s); } catch { return "?"; }
    })
    .join(", ");
}

function buildChips(a: StatusAlertsResponse): Chip[] {
  const chips: Chip[] = [];

  if (a.meter?.stale) {
    chips.push({
      key: "meter",
      tone: "bad",
      label: a.meter.age_days != null ? `Meter data ${a.meter.age_days}d old` : "Meter data missing",
      detail: a.meter.last_day
        ? `Last metered day from Octopus: ${a.meter.last_day}. Bill figures beyond it are Fox-estimated.`
        : "No Octopus consumption data recorded yet.",
    });
  }

  if ((a.lp?.failures_24h ?? 0) > 0) {
    const lf = a.lp.last_failure;
    chips.push({
      key: "lp",
      tone: "bad",
      label: `LP solve failed ×${a.lp.failures_24h}`,
      detail: lf
        ? `Last: ${lf.error_class ?? "unknown"} at ${lf.run_at_utc ?? "?"} (plan ${lf.plan_date ?? "?"})`
        : undefined,
    });
  }

  const f = a.forecast;
  if (f?.degraded) {
    let label = "PV forecast degraded";
    const ps = f.pv_source?.status;
    if (ps === "none") label = "PV forecast: none (plan uses PV = 0)";
    else if (ps === "lastgood") label = "PV forecast: reusing last good fetch";
    else if (ps === "open_meteo_fallback") label = "PV forecast: open-meteo fallback";
    else if (f.sidecar_ok === false) label = "Quartz sidecar down";
    else if (f.model_name !== "quartz-open-site") label = `PV forecast: ${f.model_name ?? "unknown"} fallback`;
    else if (f.age_s != null && f.age_s > 7200) label = `PV forecast ${Math.round(f.age_s / 3600)}h old`;
    chips.push({
      key: "forecast",
      tone: "warn",
      label,
      detail: `model=${f.model_name ?? "?"} · fetched ${f.fetched_at_utc ?? "?"} · sidecar ${f.sidecar_ok == null ? "n/a" : f.sidecar_ok ? "ok" : "down"}`,
    });
  }

  if (a.fox_drift?.in_sync === false) {
    chips.push({
      key: "fox-drift",
      tone: "warn",
      label: `Fox schedule drift${a.fox_drift.diff_count != null ? ` (${a.fox_drift.diff_count})` : ""}`,
      detail: "Live inverter schedule differs from the last LP upload — manual app edit or failed upload. Checked every 30 min.",
    });
  }

  // Plan-vs-dispatch coherence: a planned battery hold that silently became
  // SelfUse/absent (the 2026-07-10 incident). Only surfaced when the latest
  // audit (last 24h) counts one or more SEVERE divergences.
  const coh = a.coherence;
  if ((coh?.severe_count ?? 0) > 0) {
    const slots = formatSevereSlots(coh!.severe);
    chips.push({
      key: "coherence",
      tone: "bad",
      label: `Dispatch divergence: ${coh!.severe_count} severe`,
      detail:
        `Committed plan diverged from execution${coh!.result ? ` (${coh!.result})` : ""}.` +
        (slots ? ` Severe slots: ${slots}.` : "") +
        (coh!.ts ? ` Checked ${coh!.ts}.` : ""),
    });
  }

  for (const [name, q] of [["Fox", a.quota?.fox], ["Daikin", a.quota?.daikin]] as const) {
    if (!q) continue;
    if (q.blocked) {
      chips.push({ key: `quota-${name}`, tone: "bad", label: `${name} quota blocked` });
    } else if (q.used != null && q.budget != null && q.budget > 0 && q.used / q.budget >= 0.9) {
      chips.push({
        key: `quota-${name}`,
        tone: "warn",
        label: `${name} quota ${q.used}/${q.budget}`,
        detail: "Over 90% of the daily vendor API budget used.",
      });
    }
  }

  // Actuation freshness — the plan not reaching the hardware. This is the gap
  // the 2026-06-14 ~41h Fox-upload wedge slipped through (drift was "in sync"
  // because live and stored were both stale).
  const act = a.actuation;
  if (act) {
    const hrs = (h: number | null | undefined) =>
      h == null ? "" : h >= 1 ? ` (${Math.round(h)}h)` : "";
    if (act.fox?.stale) {
      chips.push({
        key: "fox-stale",
        tone: "bad",
        label: `Fox plan not uploading${hrs(act.fox.age_hours)}`,
        detail: `No successful Fox V3 upload since ${act.fox.last_upload_at ?? "?"}. The inverter may be running an obsolete schedule.`,
      });
    }
    if (act.daikin_tank?.stale) {
      chips.push({
        key: "tank-stale",
        tone: "bad",
        label: `Tank not actuating${hrs(act.daikin_tank.age_hours)}`,
        detail: `No tank action has fired since ${act.daikin_tank.last_at ?? "?"} (normally ~2×/day). The DHW schedule may not be reaching the heat pump.`,
      });
    }
    if (act.daikin_tank?.failing) {
      chips.push({
        key: "tank-failing",
        tone: "warn",
        label: `Tank writes failing (${act.daikin_tank.failed_24h})`,
        detail: "Daikin rejected this many tank writes in 24h (READ_ONLY / rate-limit / clamp).",
      });
    }
    if (act.daikin_lwt?.failing) {
      chips.push({
        key: "lwt-failing",
        tone: "warn",
        label: `LWT writes failing (${act.daikin_lwt.failed_24h})`,
        detail: "Daikin rejected this many leaving-water-temp writes in 24h.",
      });
    }
  }

  return chips;
}

/** The fast cockpit poll is failing — no fresh data is arriving at all. This is
 *  the page-level cue for the audit's "silent stale on error": rather than
 *  frozen numbers with no warning, say we're reconnecting and how old the last
 *  good read is. Only fires after ≥2 consecutive failures (one transient blip
 *  shouldn't alarm). */
function connectionChip(): Chip | null {
  const c = cockpitConn.value;
  if (!c || !pollPaused(c.failCount, c.lastFetchAt, Date.now())) return null;
  const age = ageMs(c.lastFetchAt);
  return {
    key: "conn",
    tone: "warn",
    label: "Reconnecting — live data paused",
    detail: `last update ${agoLabel(age)} · ${c.failCount} failed attempt${c.failCount === 1 ? "" : "s"}`,
  };
}

/** Staleness chip from the cockpit's own /cockpit/now poll, via the shared
 *  freshness signal — only meaningful while that poll is actually running
 *  (i.e. the user is on the cockpit and the map was published recently). */
function freshnessChip(): Chip | null {
  const at = cockpitFreshnessAt.value;
  const map = cockpitFreshness.value;
  if (!map || at == null || Date.now() - at > 2 * 60_000) return null;
  const stale = Object.entries(map).filter(([, v]) => v?.stale);
  if (stale.length === 0) return null;
  const names = stale.map(([k]) => k).join(", ");
  return {
    key: "freshness",
    tone: "warn",
    label: `Live data stale: ${names}`,
    detail: stale
      .map(([k, v]) => `${k}: ${v.age_s != null ? `${Math.round(v.age_s / 60)}m` : "?"} old`)
      .join(" · "),
  };
}

const DEBUG_CHIPS: Chip[] = [
  { key: "meter", tone: "bad", label: "Meter data 5d old", detail: "debugAlerts sample" },
  { key: "lp", tone: "bad", label: "LP solve failed ×2", detail: "debugAlerts sample" },
  { key: "forecast", tone: "warn", label: "PV forecast: open-meteo fallback", detail: "debugAlerts sample" },
  { key: "fox-drift", tone: "warn", label: "Fox schedule drift (3)", detail: "debugAlerts sample" },
];

/** All chips for the current alerts payload (+ connection / freshness cues).
 *  Shared by the shell strip and the Home status line (#879). */
export function computeChips(data: StatusAlertsResponse | null, error: Error | null): Chip[] {
  const debug = typeof location !== "undefined" && location.search.includes("debugAlerts=1");
  if (debug) return DEBUG_CHIPS;
  const chips: Chip[] = [];
  // A failed alerts request never reads as healthy: say so, and keep what the
  // last good response reported.
  if (error) chips.push({ key: "alerts-unavailable", tone: "warn", label: "Status indisponível", detail: error.message });
  if (data) chips.push(...buildChips(data));
  // Connection and per-source staleness come from the cockpit poll, not from the
  // alerts request (#967).
  const cc = connectionChip();
  if (cc) chips.push(cc);
  const fc = freshnessChip();
  if (fc) chips.push(fc);
  return chips;
}
