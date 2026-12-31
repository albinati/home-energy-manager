import { usePoll } from "../../lib/poll";
import { getStatusAlerts } from "../../lib/endpoints";
import { computeChips } from "./chips.ts";
import { Icon } from "../common/Icon";
import "./alert-strip.css";

// Anomaly strip mounted between the TopNav and the page body on EVERY route.
// Design contract: when the system is healthy it renders NOTHING — zero
// pixels, zero layout shift. Chips only appear for conditions an operator
// should react to. /status/alerts is TTL-cached server-side (60s, vendor
// reads behind longer sub-caches), so the 60s client poll is cheap and can
// never amplify into Fox/Daikin quota.
//
// Failure posture: a fetch error shows "Status indisponível" next to the last
// known chips. Silence would read as healthy. It never breaks the page.

export function AlertStrip() {
  const alerts = usePoll(getStatusAlerts, 60_000);
  const chips = computeChips(alerts.data, alerts.error);

  if (chips.length === 0) return null;

  return (
    <div class="alert-strip" role="status">
      {chips.map((c) => (
        <span key={c.key} class={`alert-chip alert-chip--${c.tone}`} title={c.detail}>
          <Icon name="warn" size={12} />
          {c.label}
        </span>
      ))}
    </div>
  );
}
