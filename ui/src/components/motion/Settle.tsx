import { useEffect, useLayoutEffect, useRef } from "preact/hooks";
import { reducedMotion } from "../../lib/motion";
import { parseDurationMs, settleEase, settlePlan, tweenValue } from "./logic";

/** A focal number that settles from its previous value when it changes. The
 *  tween writes one text node; Preact does not re-render per frame. */
export function Settle({ value, format, class: cls }: {
  value: number | null | undefined; format: (v: number) => string; class?: string;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  const shown = useRef<number | null>(null);   // what is on screen right now
  const target = useRef<number | null>(null);
  const raf = useRef(0);
  const next = value ?? null;

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const write = (v: number | null) => { shown.current = v; el.textContent = v == null ? "—" : format(v); };
    const plan = el.textContent === "" ? "set" : settlePlan(target.current, next, format, reducedMotion());
    target.current = next;
    if (plan === "keep") return;
    cancelAnimationFrame(raf.current);
    const from = shown.current;
    if (plan === "set" || next == null || from == null || document.visibilityState !== "visible") { write(next); return; }
    const dur = parseDurationMs(getComputedStyle(el).getPropertyValue("--dur-slow"), 700);
    let t0: number | null = null;
    const step = (now: number) => {
      t0 ??= now;
      const p = Math.min(1, (now - t0) / dur);
      write(tweenValue(from, next, p, settleEase));
      if (p < 1) raf.current = requestAnimationFrame(step);
    };
    raf.current = requestAnimationFrame(step);
  });
  useEffect(() => () => cancelAnimationFrame(raf.current), []);

  return <span ref={ref} class={cls} />;
}
