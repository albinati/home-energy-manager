import type { CockpitNow } from "../../../lib/types";
import { Icon } from "../../common/Icon";
import { Settle } from "../../motion/Settle";
import { flowDurationS } from "../../motion/logic";
import { agoraStale } from "../simple/logic";
import { flowModel, flowCaption, fmt, type FlowPill } from "./dayChart";
import "../../../styles/home-v3-day.css";

// "Agora" (#898, #963): live house balance. Each source / destination is a flow
// track whose dot speed follows its kW; the house is the focal figure. "Entra"
// (sol, rede importando, bateria descarregando) flows out of the device; "Vai
// para" (bateria carregando, rede exportando) runs reversed, into it. Source:
// /cockpit/now state (10 s poll). Stale Fox data keeps the "(há N min)" marker
// and stops the tracks: nothing moves on an old reading.
// clamped: the settle overshoots and must never read "-0,0" on the way down
const kwText = (v: number) => fmt(Math.max(0, v), 1);

function Row({ p, into, stale }: { p: FlowPill; into: boolean; stale: boolean }) {
  const dur = stale ? null : flowDurationS(p.kw);
  return (
    <div class={`dc-row dc-row--${p.key}${dur == null ? " is-still" : ""}`}>
      <span class={`dc-dot dc-dot--${p.key}`} aria-hidden="true" />
      <span class="dc-row-label">{p.label}</span>
      <span class={`dc-track${into ? " is-reverse" : ""}`} aria-hidden="true"
            style={dur != null ? ({ "--flow-dur": `${dur.toFixed(2)}s` } as never) : undefined} />
      <strong class="dc-row-kw"><Settle value={p.kw} format={kwText} /> kW</strong>
    </div>
  );
}

export function AgoraFlow({ now }: { now: CockpitNow }) {
  const m = flowModel(now.state);
  if (m.sources.length === 0 && m.sinks.length === 0) return null;
  const stale = agoraStale(now);
  const house = m.sinks.find((p) => p.key === "casa");
  const sinks = m.sinks.filter((p) => p.key !== "casa");
  return (
    <section class="hs-card dc-flow" aria-label="Agora">
      <h2 class="hs-eyebrow">Agora · energia indo e vindo{stale}</h2>
      <div class="dc-flow-body">
        <div class="dc-flow-rows">
          <div class="dc-flow-group" role="group" aria-label="Entra">
            {m.sources.map((p) => <Row key={p.key} p={p} into={false} stale={!!stale} />)}
          </div>
          {sinks.length > 0 && (
            <div class="dc-flow-group" role="group" aria-label="Vai para">
              {sinks.map((p) => <Row key={p.key} p={p} into stale={!!stale} />)}
            </div>
          )}
        </div>
        {house && (
          <div class="dc-house">
            <span class="dc-house-label"><Icon name="house" size={16} />{house.label}</span>
            <span class="dc-house-kw hs-big">
              <Settle class="hs-num" value={house.kw} format={kwText} />
              <span class="hs-unit">kW</span>
            </span>
          </div>
        )}
      </div>
      <p class="dc-flow-cap">{flowCaption(m)}</p>
    </section>
  );
}
