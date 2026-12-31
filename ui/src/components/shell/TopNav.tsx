import { useEffect, useState } from "preact/hooks";
import { Link, useLocation } from "wouter-preact";
import { ThemeToggle } from "./ThemeToggle";
import { AdminButton } from "./AdminButton";
import { PeriodNavigator } from "./PeriodNavigator";
import { Icon } from "../common/Icon";
import { useThumb } from "../motion/useThumb";
import { role } from "../../lib/auth";
import { plannerTz } from "../../lib/plannerTz";

// Period control only where the page follows it (Insights). Home has none (#879).
const periodRoutes = ["/insights"];

/** House wall clock (planner timezone), HH:MM, ticking every 20 s. */
function Clock() {
  const tz = plannerTz.value;
  const fmt = () => {
    const o = { hour: "2-digit", minute: "2-digit", hour12: false } as const;
    try { return new Date().toLocaleTimeString("pt-BR", { ...o, timeZone: tz }); }
    catch { return new Date().toLocaleTimeString("pt-BR", o); }
  };
  const [t, setT] = useState(fmt);
  useEffect(() => {
    setT(fmt());
    const id = setInterval(() => setT(fmt()), 20_000);
    return () => clearInterval(id);
  }, [tz]);
  return <span class="nav-clock" aria-label="Hora da casa">{t}</span>;
}

// Chrome (#879): brand · Casa · Insights · Ajustes (admin) · clock. The Journal
// (/report) is no longer in the nav: reachable from Insights and Settings. The brand
// is also the home link; on phones the links collapse into the brand.
export function TopNav() {
  const [path] = useLocation();
  const isAdmin = role.value === "admin";
  const tabs = useThumb<HTMLElement>();
  const on = (p: string) => ({ class: `nav-link nav-link--text${path === p ? " active" : ""}`, "data-active": path === p ? true : undefined });
  return (
    <header class="topnav">
      <div class="topnav-inner">
        <Link href="/" class="brand">
          <span class="brand-mark">H</span>
          <span class="brand-name">HEM</span>
        </Link>
        <nav class="topnav-tabs thumbed" ref={tabs} aria-label="Primary">
          <Link href="/" {...on("/")}>Casa</Link>
          <Link href="/insights" title="Insights" {...on("/insights")}>
            Insights
          </Link>
          {isAdmin && (
            <Link href="/settings" title="Ajustes" aria-label="Ajustes" {...on("/settings")}>
              <Icon name="settings" size={14} /><span class="nav-label">Ajustes</span>
            </Link>
          )}
        </nav>
        <span class="topnav-spacer" />
        {periodRoutes.includes(path) && <PeriodNavigator variant="chrome" weekOnly />}
        <Clock />
        <AdminButton />
        <ThemeToggle />
      </div>
    </header>
  );
}
