import { Icon } from "../common/Icon";
import "./settings.css";

type BatchStage = "edit" | "simulate" | "apply";

interface BatchBarProps {
  pendingCount: number;
  busy: boolean;
  stage: BatchStage;
  onSimulate: () => void;
  onDiscardAll: () => void;
  /** Why the pending edit cannot be simulated yet (client-side validation). */
  blocked?: string;
}

// Sticky bottom bar that walks the user through the 3-step flow:
//   1. Edit          (they're tweaking values; pendingCount > 0)
//   2. Simulate      (modal open; reviewing diff + warnings + sim id)
//   3. Apply         (committing with X-Simulation-Id; on success, clears)
// The current stage is highlighted; future stages are dim; past stages tick.
export function BatchBar({ pendingCount, busy, stage, onSimulate, onDiscardAll, blocked }: BatchBarProps) {
  const visible = pendingCount > 0 || stage !== "edit";
  return (
    <div class={`batch-bar${visible ? " is-visible" : ""}`} role="region" aria-label="Alterações pendentes">
      <div class="batch-bar-inner">
        <div class="batch-stages" aria-label="Etapas">
          <Stage n={1} label="Editar" sub={pendingCount === 0 ? "sem alterações" : `${pendingCount} alteraç${pendingCount === 1 ? "ão" : "ões"}`}
                 active={stage === "edit"} done={stage !== "edit"} />
          <span class="batch-stages-arrow"><Icon name="chevron" size={12} /></span>
          <Stage n={2} label="Simular" sub="ver o que muda" active={stage === "simulate"} done={stage === "apply"} />
          <span class="batch-stages-arrow"><Icon name="chevron" size={12} /></span>
          <Stage n={3} label="Aplicar" sub="gravar os ajustes" active={stage === "apply"} done={false} />
        </div>
        {blocked && <p class="batch-blocked" role="alert">{blocked}</p>}
        <div class="batch-bar-actions">
          <button type="button" class="btn btn--ghost" onClick={onDiscardAll} disabled={busy || pendingCount === 0}>
            Descartar tudo
          </button>
          <button type="button" class="btn btn--primary" onClick={onSimulate} disabled={busy || pendingCount === 0 || !!blocked}>
            {busy ? "Aguarde…" : "Simular"}
          </button>
        </div>
      </div>
    </div>
  );
}

function Stage({ n, label, sub, active, done }: { n: number; label: string; sub: string; active: boolean; done: boolean }) {
  return (
    <div class={`batch-stage${active ? " is-active" : ""}${done ? " is-done" : ""}`}>
      <div class="batch-stage-num">{done ? <Icon name="check" size={12} /> : n}</div>
      <div class="batch-stage-text">
        <div class="batch-stage-label">{label}</div>
        <div class="batch-stage-sub">{sub}</div>
      </div>
    </div>
  );
}
