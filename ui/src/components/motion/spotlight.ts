import { reducedMotion } from "../../lib/motion";

const CARDS = ".hs-card, .hs-tile, .hv3-batt, .set-card, .is-tile, .is-row";

/** Pointer-follow highlight: ONE delegated listener that writes --mx/--my on the
 *  card under the pointer. No component re-renders. Off for touch and under
 *  reduce-motion. */
export function installSpotlight(): void {
  if (typeof document === "undefined") return;
  let lit: HTMLElement | null = null;
  let last: PointerEvent | null = null;
  let raf = 0;
  const clear = () => { lit?.removeAttribute("data-spot"); lit = null; };
  const paint = () => {
    raf = 0;
    const e = last;
    if (!e) return;
    if (reducedMotion()) { clear(); return; }
    const card = e.target instanceof Element ? e.target.closest<HTMLElement>(CARDS) : null;
    if (card !== lit) clear();
    if (!card) return;
    const r = card.getBoundingClientRect();
    card.style.setProperty("--mx", `${Math.round(e.clientX - r.left)}px`);
    card.style.setProperty("--my", `${Math.round(e.clientY - r.top)}px`);
    card.setAttribute("data-spot", "");
    lit = card;
  };
  document.addEventListener("pointermove", (e) => {
    if (e.pointerType !== "mouse") { last = null; clear(); return; }
    last = e;
    if (!raf) raf = requestAnimationFrame(paint);
  }, { passive: true });
  document.documentElement.addEventListener("pointerleave", () => { last = null; clear(); });
}
