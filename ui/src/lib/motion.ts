// Motion preference. Default "auto": follow the OS `prefers-reduced-motion`.
// An explicit choice stored in localStorage wins: "on" keeps motion even with
// the OS setting on, "off" forces reduced.
export type MotionPref = "on" | "auto" | "off";

const KEY = "hem.motion";

export function motionPref(): MotionPref {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "on" || v === "auto" || v === "off") return v;
  } catch { /* ignore */ }
  return "auto";
}

export function setMotionPref(p: MotionPref): void {
  try { localStorage.setItem(KEY, p); } catch { /* ignore */ }
  applyMotionClass();
}

function osReduced(): boolean {
  return typeof window !== "undefined"
    && typeof window.matchMedia === "function"
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

// The single source of truth used by every animation gate (JS + CSS class).
export function reducedMotion(): boolean {
  const p = motionPref();
  if (p === "on") return false;
  if (p === "off") return true;
  return osReduced(); // "auto"
}

// Toggle the html class so the CSS reduce-motion rules apply only when OUR
// logic says reduced — not whenever the OS says so (which the override beats).
export function applyMotionClass(): void {
  if (typeof document === "undefined") return;
  document.documentElement.classList.toggle("hem-reduce-motion", reducedMotion());
}

/** Apply the class now and again whenever the OS setting changes. */
export function watchMotionPreference(): void {
  applyMotionClass();
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return;
  window.matchMedia("(prefers-reduced-motion: reduce)").addEventListener?.("change", applyMotionClass);
}
