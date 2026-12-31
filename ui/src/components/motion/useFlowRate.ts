import { useLayoutEffect, useRef } from "preact/hooks";
import { reducedMotion } from "../../lib/motion";

/** Sets the speed of an element's CSS loop (its ::before included) through the
 *  Web Animations API. updatePlaybackRate keeps the current phase, so the dots
 *  do not jump when kW changes. Without the API the loop keeps its CSS speed. */
export function useFlowRate(rate: number | null) {
  const ref = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (rate == null || !el || typeof el.getAnimations !== "function" || reducedMotion()) return;
    for (const a of el.getAnimations({ subtree: true })) {
      if (typeof a.updatePlaybackRate === "function") a.updatePlaybackRate(rate);
    }
  });
  return ref;
}
