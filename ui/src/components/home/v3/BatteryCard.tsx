import { Fragment } from "preact";
import { Icon } from "../../common/Icon";
import type { CockpitNow, PlanFrontsResponse } from "../../../lib/types";
import { agoraStale } from "../simple/logic";
import { Settle } from "../../motion/Settle";
import { batteryCardModel, type FoxHealth } from "./batteryCard";
import "../../../styles/home-v3-battery.css";

// clamped: the settle overshoots a little and must never read 101 %
const pctText = (v: number) => String(Math.max(0, Math.min(100, Math.round(v))));

// Read-only on purpose: the plan decides when to charge (no manual control).
export function BatteryCard({ now, fronts, health }: {
  now: CockpitNow; fronts: PlanFrontsResponse | null; health?: FoxHealth | null;
}) {
  const m = batteryCardModel(now, fronts, health);
  const pct = m.socPct != null ? Math.max(0, Math.min(100, m.socPct)) : 0;
  return (
    <section class="hv3-batt" aria-label="Bateria">
      <h2 class="hs-eyebrow"><Icon name="battery" size={14} />Bateria</h2>
      <div class="hs-big">
        <Settle class="hs-num" value={m.socPct} format={pctText} />
        {m.socPct != null && <span class="hs-unit">%</span>}
        {m.stateWord && <span class={`hv3-batt-state hv3-batt-state--${m.stateTone}`}>{m.stateWord}{agoraStale(now)}</span>}
      </div>
      {m.socPct != null && (
        <div>
          <div class="hv3-batt-bar" role="img" aria-label={`Carga ${Math.round(pct)}%`}>
            <div class="hv3-batt-clip">
              <div class={`hv3-batt-fill${m.stateTone === "charge" && !agoraStale(now) ? " is-charging" : ""}`}
                   style={{ transform: `translateX(${pct - 100}%)` }} />
            </div>
            {m.reservePct != null && <div class="hv3-batt-reserve" title="reserva" style={{ left: `${m.reservePct}%` }} />}
          </div>
          <div class="hv3-batt-scale">
            <span>{m.reservePct != null ? `reserva ${Math.round(m.reservePct)}%` : ""}</span>
            <span>{m.target ? `meta ${m.target.pct}% às ${m.target.at}` : ""}</span>
          </div>
        </div>
      )}
      {m.rows.length > 0 && (
        <dl class="hv3-batt-rows">
          {m.rows.map((r) => (
            <Fragment key={r.key}>
              <dt>{r.label}</dt>
              <dd class={r.tone === "dim" ? "" : `hv3-tone-${r.tone}`}>{r.text}</dd>
            </Fragment>
          ))}
        </dl>
      )}
      <p class="hv3-batt-note">Quem decide quando carregar é o plano; sem botão manual de propósito.</p>
    </section>
  );
}
