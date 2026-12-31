import { useEffect } from "preact/hooks";
import { usePoll } from "../lib/poll";
import { getCockpitNow, getPlanFronts, getStatusAlerts, getDhwBoost } from "../lib/endpoints";
import { Spinner } from "../components/common/Spinner";
import { computeChips, type Chip } from "../components/shell/chips.ts";
import { pollPaused } from "../lib/conn";
import { StatusLine } from "../components/home/simple/StatusLine";
import { AgoraFlow } from "../components/home/v3/AgoraFlow";
import { DayCard } from "../components/home/v3/DayCard";
import { BatteryCard } from "../components/home/v3/BatteryCard";
import { MoneyCard } from "../components/home/simple/MoneyCard";
import { ModeBox } from "../components/home/simple/ModeBox";
import { WaterCard } from "../components/home/v3/WaterCard";
import { HeatingCard } from "../components/home/v3/HeatingCard";
import {
  buildStatus, holidayFlags, footerLine,
} from "../components/home/simple/logic";
import { publishFreshness, publishCockpitConn } from "../lib/freshness";
import { buildSha } from "../lib/api";
import { role } from "../lib/auth";
import { plannerTz } from "../lib/plannerTz";
import "../styles/home-simple.css";
import "../styles/home-v3.css";

// Dev-only fixture switch (`?mock=1`); eliminated from the production bundle.
const MOCK = import.meta.env.DEV && new URLSearchParams(location.search).get("mock") === "1";

// Home (#879, v3 #897): reads /cockpit/now (10 s),
// /plan/fronts (60 s), /status/alerts (60 s), /dhw/boost (60 s, shared by the O dia Água lane and
// the Água quente card) and, inside the O dia card, /pv/today, /execution/today,
// /scheduler/timeline (120 s) and /plan/fronts?date=tomorrow; /whoami is fetched by the app
// shell. No chart library is imported on this route.
export default function Landing() {
  const now = usePoll(async () => {
    if (import.meta.env.DEV && MOCK) return (await import("../lib/mock/cockpit")).MOCK_COCKPIT;
    return getCockpitNow();
  }, 10_000);
  const fronts = usePoll(async () => {
    if (import.meta.env.DEV && MOCK) return (await import("../lib/mock/planFronts")).MOCK_PLAN_FRONTS;
    return getPlanFronts();
  }, 60_000);
  const alerts = usePoll(getStatusAlerts, 60_000);
  // One /dhw/boost poll for the whole page: WaterCard (button + state) and the O dia Água lane.
  const boost = usePoll(async () => {
    if (import.meta.env.DEV && MOCK) return (await import("../lib/mock/dhwBoost")).mockDhwBoost();
    return getDhwBoost();
  }, 60_000);

  // Keep the shared freshness map fresh for the alert chips (cleared on unmount).
  useEffect(() => { publishFreshness(now.data?.freshness); }, [now.data]);
  useEffect(() => { publishCockpitConn({ failCount: now.failCount, lastFetchAt: now.lastFetchAt }); }, [now.failCount, now.lastFetchAt]);
  useEffect(() => () => { publishFreshness(null); publishCockpitConn(null); }, []);
  useEffect(() => { plannerTz.value = now.data?.planner_tz; }, [now.data?.planner_tz]);

  if (now.loading && !now.data) {
    return <div class="hs"><Spinner label="Carregando…" /></div>;
  }
  if (!now.data) {
    return (
      <div class="hs">
        <p class="hs-muted">Painel indisponível: {now.error?.message || "sem dados"}</p>
        <button class="btn" onClick={() => now.refresh()}>Tentar de novo</button>
      </div>
    );
  }

  const data = now.data;
  const f = fronts.data;
  const nowMs = Date.parse(data.now_utc);
  // Same threshold as the AlertStrip connection chip: nothing "live" keeps moving.
  const pausedMs = now.lastFetchAt != null && pollPaused(now.failCount, now.lastFetchAt, Date.now())
    ? Date.now() - now.lastFetchAt : null;
  const holiday = holidayFlags(data);
  // An unreachable /status/alerts must not read as "Tudo normal".
  // computeChips still adds the connection chip when the alerts request failed (#967).
  const chips: Chip[] = alerts.error && !alerts.data
    ? [{ key: "alerts-unavailable", tone: "warn", label: "Status indisponível", detail: alerts.error.message },
       ...computeChips(null, alerts.error)]
    : computeChips(alerts.data, alerts.error);
  const sha = buildSha();
  const planRunAt = f?.battery && !f.battery.error ? f.battery.plan_run_at : null;

  return (
    <div class="hs">
      <h1 class="sr-only">Casa</h1>
      <StatusLine chips={chips} text={buildStatus({ now: data, fronts: f })} />
      <AgoraFlow now={data} pausedMs={pausedMs} />
      <DayCard now={data} fronts={f} holiday={holiday} boost={boost.data} />

      <div class="hv3-cards">
        <BatteryCard now={data} pausedMs={pausedMs} fronts={f} health={{ in_sync: alerts.data?.fox_drift?.in_sync, actuation_stale: alerts.data?.actuation?.fox?.stale }} />
        <HeatingCard now={data} fronts={f} onChanged={() => fronts.refresh()} />
        <WaterCard now={data} paused={pausedMs != null} fronts={f} nowMs={nowMs} tz={data.planner_tz} boost={boost}
                   onChanged={() => { void now.refresh(); void fronts.refresh(); }} />
      </div>

      <MoneyCard fronts={f} />

      {role.value === "admin" && (
        <ModeBox vacation={data.vacation} preset={data.modes?.optimization_preset}
                 battery={f?.battery} tariff={f?.tariff} nowMs={nowMs} tz={data.planner_tz}
                 onChanged={() => { void now.refresh(); void fronts.refresh(); }} />
      )}

      <p class="hs-footer">{footerLine(data, planRunAt, sha.length > 7 ? sha.slice(0, 7) : sha)}</p>
    </div>
  );
}
