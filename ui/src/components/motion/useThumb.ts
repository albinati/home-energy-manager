import { useLayoutEffect, useRef } from "preact/hooks";

/** Sliding thumb / active indicator: measures the child marked data-active and
 *  writes its box as CSS variables on the container (class "thumbed"). The first
 *  placement is instant; only later moves animate (CSS, so reduce-motion
 *  collapses it). */
export function useThumb<T extends HTMLElement>() {
  const ref = useRef<T>(null);
  const placed = useRef(false);
  const measure = () => {
    const box = ref.current;
    if (!box) return;
    const el = box.querySelector<HTMLElement>(":scope > [data-active]");
    if (!el || el.offsetWidth === 0) { box.removeAttribute("data-thumb"); placed.current = false; return; }
    box.style.setProperty("--thumb-x", `${el.offsetLeft}px`);
    box.style.setProperty("--thumb-y", `${el.offsetTop}px`);
    box.style.setProperty("--thumb-w", `${el.offsetWidth}px`);
    box.style.setProperty("--thumb-h", `${el.offsetHeight}px`);
    if (!placed.current) {
      placed.current = true;
      box.setAttribute("data-thumb", "still");
      requestAnimationFrame(() => { if (box.hasAttribute("data-thumb")) box.setAttribute("data-thumb", "move"); });
    }
  };
  useLayoutEffect(measure);
  // font swap, resize and label changes move the items without a re-render
  useLayoutEffect(() => {
    const box = ref.current;
    if (!box || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(box);
    for (const c of Array.from(box.children)) ro.observe(c);
    return () => ro.disconnect();
  }, []);
  return ref;
}
