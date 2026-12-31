import { useState } from "preact/hooks";
import { motionPref, setMotionPref, type MotionPref } from "../../lib/motion";
import { useThumb } from "../motion/useThumb";

export const MOTION_OPTIONS: { value: MotionPref; label: string }[] = [
  { value: "on", label: "Ligadas" },
  { value: "auto", label: "Auto" },
  { value: "off", label: "Desligadas" },
];

/** Device-local (localStorage), applied at once: not a server setting, so it
 *  never goes through the simulate/apply batch bar. */
export function MotionControl() {
  const [pref, setPref] = useState<MotionPref>(motionPref);
  const seg = useThumb<HTMLDivElement>();
  return (
    <section class="set-card motion-card" aria-labelledby="motion-title">
      <div>
        <h2 class="motion-title" id="motion-title">Animações</h2>
        <p class="motion-hint">Auto segue o sistema operacional. Vale só neste aparelho.</p>
      </div>
      <div class="motion-seg thumbed" ref={seg} role="group" aria-labelledby="motion-title">
        {MOTION_OPTIONS.map((o) => (
          <button key={o.value} type="button" aria-pressed={pref === o.value}
                  data-active={pref === o.value ? true : undefined}
                  onClick={() => { setMotionPref(o.value); setPref(o.value); }}>
            {o.label}
          </button>
        ))}
      </div>
    </section>
  );
}
