import { useEffect, useRef, useState } from "preact/hooks";
import { useFetch } from "../../lib/poll";
import { getDhwBoost, getPlanFronts } from "../../lib/endpoints";
import { plannerTz } from "../../lib/plannerTz";
import { Toggle, Stepper } from "../common/Inputs";
import { Settle } from "../motion/Settle";
import { Icon } from "../common/Icon";
import {
  END_RANGE, START_RANGE, TARGET_MAX_C, TARGET_MIN_C, WARMUP_END_KEY, WARMUP_START_KEY, WARMUP_TARGET_KEY,
  boostLine, commandedTarget, dayStrip, hourLabel, minuteLabel, morningCopy, stripAlt, stripTicks, tariffLane, validateMorning,
  type Morning, type StripSegment,
} from "./morning.ts";

/** The reheat differential the #961 copy quotes, used while the live calibrated
 *  one (/dhw/boost) is not available: still loading, or the request failed. */
const COPY_DIFFERENTIAL_C = 6;
const BAR_MIN_C = 30;
const BAR_MAX_C = 60;
const DAY = 1440;
const pct = (m: number) => (m / DAY) * 100;
const int = (v: number) => String(Math.round(v * 10) / 10).replace(".", ",");

const MOCK = import.meta.env.DEV && new URLSearchParams(location.search).get("mock") === "1";

const BAND_CLASS: Record<string, string> = { band_cheap: "cheap", band_day: "day", band_peak: "peak" };

export function MorningWarmupCard({ value, dirty, onChange, onRevert, errors, normalTargetC, preset, daikinMode, revision }: {
  /** pending-or-committed settings */
  value: Morning;
  dirty: boolean;
  onChange: (key: string, value: number) => void;
  onRevert: () => void;
  /** per-key apply failures from the server */
  errors: string[];
  normalTargetC: number | null;
  preset: string;
  daikinMode: string;
  /** bumped on every successful apply: the plan is read again */
  revision: number;
}) {
  const fronts = useFetch(async () => {
    if (import.meta.env.DEV && MOCK) return (await import("../../lib/mock/planFronts")).MOCK_PLAN_FRONTS;
    return getPlanFronts();
  }, [revision]);
  const boost = useFetch(async () => {
    if (import.meta.env.DEV && MOCK) return (await import("../../lib/mock/dhwBoost")).mockDhwBoost();
    return getDhwBoost();
  }, [revision]);

  const on = value.target !== 0;
  const lastOn = useRef<number | null>(null);
  // the whole degree the server will command
  const target = commandedTarget(value.target);
  if (on) lastOn.current = target;
  // Turning it on proposes the last target, else the house's own normal target.
  const proposal = lastOn.current
    ?? commandedTarget(Math.max(TARGET_MIN_C, Math.min(TARGET_MAX_C, normalTargetC ?? TARGET_MIN_C)));

  const error = validateMorning(value);
  const f = fronts.data;
  const tk = f?.tank && !f.tank.error ? f.tank : null;
  const warmupHour = tk?.decision?.warmup_hour ?? null;
  const normalMode = preset === "" || preset === "normal";
  const afterWarmup = on && warmupHour != null && value.end >= warmupHour;
  const tz = plannerTz.value ?? "Europe/London";
  const segs = f ? dayStrip({
    date: f.date, tz, windows: tk?.windows,
    morning: on && normalMode && !afterWarmup ? value : null,
  }) : [];
  const lane = f?.tariff && !f.tariff.error ? tariffLane(f.tariff.windows, f.date, tz) : [];
  // re-render when the boost ends, so its line goes away on an open page
  const [, setBoostEnded] = useState(0);
  const boostUntil = boost.data?.active ? boost.data.until_utc : null;
  useEffect(() => {
    const ms = boostUntil ? Date.parse(boostUntil) - Date.now() : NaN;
    if (!(ms > 0)) return;
    const id = window.setTimeout(() => setBoostEnded((n) => n + 1), ms + 500);
    return () => clearTimeout(id);
  }, [boostUntil]);
  const diff = boost.data?.reheat_differential_c ?? COPY_DIFFERENTIAL_C;

  return (
    <section class={`set-card mw${dirty ? " is-dirty" : ""}`} aria-labelledby="mw-title">
      <div class="mw-head">
        <div class="mw-head-text">
          <h3 class="mw-title" id="mw-title"><Icon name="droplet" size={16} />Água quente de manhã</h3>
          <p class="mw-sub">Aquece o tanque de madrugada para os banhos da manhã.</p>
        </div>
        <Toggle value={on} ariaLabel="Água quente de manhã"
                onChange={(v) => onChange(WARMUP_TARGET_KEY, v ? proposal : 0)} />
      </div>

      {on && (
        <div class="mw-target">
          <div class="mw-target-head">
            <label for="mw-target" class="mw-label">Meta de manhã</label>
            <span class="mw-big"><Settle value={target} format={int} /> °C</span>
          </div>
          <div class="mw-slider">
            <button type="button" class="set-step-btn" aria-label="Diminuir meta de manhã"
                    disabled={target <= TARGET_MIN_C}
                    onClick={() => onChange(WARMUP_TARGET_KEY, Math.max(TARGET_MIN_C, target - 1))}>−</button>
            <input id="mw-target" type="range" class="slider-input-range" min={TARGET_MIN_C} max={TARGET_MAX_C} step={1}
                   value={target}
                   style={{ "--fill": `${Math.max(0, Math.min(100, ((target - TARGET_MIN_C) / (TARGET_MAX_C - TARGET_MIN_C)) * 100))}%` }}
                   onInput={(e) => onChange(WARMUP_TARGET_KEY, Number((e.currentTarget as HTMLInputElement).value))} />
            <button type="button" class="set-step-btn" aria-label="Aumentar meta de manhã"
                    disabled={target >= TARGET_MAX_C}
                    onClick={() => onChange(WARMUP_TARGET_KEY, Math.min(TARGET_MAX_C, target + 1))}>+</button>
          </div>
        </div>
      )}

      {/* the server checks the window even when off, so it stays editable after an invalid edit */}
      {(on || error) && (
        <div class="mw-hours">
          <div class="mw-hour">
            <span class="mw-label">A partir das</span>
            <Stepper label="Início do aquecimento de manhã" value={value.start} {...START_RANGE} format={hourLabel}
                     onChange={(n) => onChange(WARMUP_START_KEY, n)} />
          </div>
          <div class="mw-hour">
            <span class="mw-label">Até às</span>
            <Stepper label="Fim do aquecimento de manhã" value={value.end} {...END_RANGE} format={hourLabel}
                     onChange={(n) => onChange(WARMUP_END_KEY, n)} />
          </div>
        </div>
      )}

      {error && <p class="mw-error" role="alert">{error}</p>}
      {errors.map((e) => <p key={e} class="mw-error" role="alert">{e}</p>)}

      {on && !error && (
        <p class="mw-copy">
          {morningCopy(value, diff)} Vale a partir do próximo replanejamento; se o aquecimento da manhã
          já começou, a nova meta só vale no dia seguinte.
        </p>
      )}
      {!on && <p class="mw-copy mw-muted">Desligado: não há aquecimento programado de manhã.</p>}
      {on && !normalMode && <p class="mw-note">Só vale no modo Normal da casa; no modo atual não há aquecimento de manhã.</p>}
      {afterWarmup && <p class="mw-note">O fim precisa ser antes do aquecimento do dia ({hourLabel(warmupHour as number)}); assim não há aquecimento de manhã.</p>}
      {daikinMode === "passive" && <p class="mw-note">O HEM está só observando a Daikin: nada disso é enviado à bomba.</p>}

      <DayStrip segs={segs} lane={lane} boost={boostLine(boost.data, tz, Date.now())} loading={fronts.loading && !f} planMissing={!fronts.loading && !tk} preview={dirty} />

      {dirty && <button type="button" class="set-link mw-revert" onClick={onRevert}><Icon name="revert" size={14} />Desfazer nesta seção</button>}
    </section>
  );
}

function DayStrip({ segs, lane, boost, loading, planMissing, preview }: {
  segs: StripSegment[];
  lane: { from: number; to: number; key: string }[];
  boost: string | null;
  loading: boolean;
  planMissing: boolean;
  preview: boolean;
}) {
  return (
    <div class="mw-strip">
      <p class="mw-eyebrow">Meta do tanque ao longo do dia</p>
      {loading && <p class="mw-muted">Carregando o plano…</p>}
      {!loading && (
        <>
          <div class="mw-plot" role="img" aria-label={stripAlt(segs)}>
            {segs.map((s) => {
              const h = Math.max(0, Math.min(1, (s.target - BAR_MIN_C) / (BAR_MAX_C - BAR_MIN_C)));
              return (
                <div key={s.from} class={`mw-seg mw-seg--${s.source === "setback" ? "low" : "warm"}`}
                     style={{ left: `${pct(s.from)}%`, width: `${pct(s.to - s.from)}%` }}>
                  {/* height by translate: the label rides the top of the fill */}
                  <div class="mw-fill" style={{ transform: `translateY(${(1 - h) * 100}%)` }}>
                    {pct(s.to - s.from) >= 9 && <span>{int(s.target)}°</span>}
                  </div>
                </div>
              );
            })}
          </div>
          {lane.length > 0 && (
            <div class="mw-lane" aria-hidden="true">
              {lane.map((b) => (
                <i key={b.from} class={`mw-band mw-band--${BAND_CLASS[b.key] ?? "day"}`}
                   style={{ left: `${pct(b.from)}%`, width: `${pct(b.to - b.from)}%` }} />
              ))}
            </div>
          )}
          <div class="mw-ticks" aria-hidden="true">
            {stripTicks(segs).map((m) => (
              <span key={m} style={{ left: `${pct(m)}%` }} class={m === 0 ? "is-first" : m === DAY ? "is-last" : ""}>
                {minuteLabel(m).slice(0, 2)}
              </span>
            ))}
          </div>
          {boost && <p class="mw-note">{boost}</p>}
          {lane.length > 0 && <p class="mw-legend">Faixa de baixo: verde = barata, cinza = dia, laranja = pico.</p>}
          <p class="mw-legend">
            {planMissing
              ? "O plano do resto do dia não está disponível agora; aparece só a janela da manhã."
              : "Manhã como está nos ajustes (não é o registro do que já aconteceu), resto pelo plano de hoje. Trechos sem dado ficam em branco."}
            {preview ? " Prévia com alterações ainda não aplicadas." : ""}
          </p>
        </>
      )}
    </div>
  );
}
