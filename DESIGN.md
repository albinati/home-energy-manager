# Design System — Home Energy Manager (HEM) cockpit

Source of truth for all visual + UI decisions. Read this before any UI change.
Token values are authoritative in `ui/src/styles/tokens.css`; this file is the
rationale + the rules. When they disagree, fix the drift, don't fork the values.

## Product Context
- **What this is:** ops console for a UK residential solar + battery + heat-pump
  system on **Cosy Octopus**, a banded tariff with three flat prices (cheap,
  day, peak; rates come from `/plan/fronts.tariff`) on the local clock. The UI monitors the plan
  **per band** (what the house, tank and battery will do in each band, and what
  was actually spent), never a 48-point price curve. Tariffs are classified by
  the backend (`tariff_structure_kind` = `banded` | `dynamic`, per-slot
  `price_band`, band-midpoint thresholds); the UI never computes percentile
  tiers. Agile-only vocabulary (negative-price lane, "Agile" labels) appears
  only when `tariff_structure_kind === "dynamic"`. Copy is pt-BR, with no solver
  jargon (LP, slot, kind, offset, SoC floor) on the surface.
- **Who it's for:** the home's owner/operator. Viewer-by-default (shareable,
  read-only); admin unlocks controls with a token.
- **Project type:** information-dense ops console / control surface. NOT marketing.
- **Stack:** Preact 10 + wouter, Vite 5 + TypeScript (strict), ECharts 5
  (lazy chunk), `@preact/signals`, plain CSS + custom properties (no Tailwind,
  no CSS-in-JS). Served by nginx in a separate `hem-ui` container.
- **Routes:**
  - `/` Home v3 (#897, #963): status line, "Agora" (flow tracks + the house
    figure), "O dia" (sol / bateria / consumo chart with tariff, heating and water
    lanes), Bateria / Aquecimento / Água quente cards, money (today + Octopus
    bill), house mode (admin).
  - `/insights` recommendations ("O que fazer"), the week (bill, energy per
    band, solar, battery arbitrage) and the house (cooling/heating rates);
    detailed charts and the fair-tariff comparison sit behind each tile's
    "ver mais".
  - `/settings` (admin) Conforto, Água quente (with the "Água quente de manhã"
    card), Conta, the device-local "Animações" control, and a collapsed,
    searchable Avançado with every runtime key; simulate then apply batch flow.
  - `/report` Journal / "Registro de ações" (admin). Not in the top nav:
    reachable from Insights (battery tile, "ver mais") and from Settings.

## Aesthetic Direction
- **Direction:** a quiet instrument on neutral graphite: borderless,
  monochrome-first, data-dense. Hierarchy from size + weight + elevation, not
  color or chrome. Color and movement are reserved for what the house is doing.
- **Decoration level:** restrained. Cards float on a faint hairline, a specular
  top line and a two-layer shadow; a neutral highlight follows the mouse. One
  calm neutral glow drifts behind the page.
- **Mood:** serious instrument for a real system. Honest, quiet, alive.
- **Performance is a design constraint:** above-the-fold load ~0.2s on a 2-vCPU /
  4GB ARM box. Any visual choice that costs that budget is wrong by default.

## Typography (Geist, self-hosted)
- **Stack (`--font-sans`):** `"Geist"`, two metric-matched local fallbacks (Arial /
  Liberation Sans, Roboto), then the system stack.
- **Mono (`--font-mono`):** `"Geist Mono"` (timestamps, code).
- **Why:** owner decision 2026-12-31. Geist (SIL OFL) has clear tabular figures
  and gives the console one voice on every device.
- **Loading rules:** fonts ship in the bundle (`@fontsource-variable/*`, latin
  subset, `styles/fonts.css`). No request to a font host, ever: the app lives on
  a private network. `font-display: swap`; only the UI face is preloaded (~30 kB,
  one variable file for every weight); the fallbacks carry `size-adjust` /
  `ascent-override` so the swap does not move the layout.
- **Numbers:** `font-variant-numeric: tabular-nums` on all focal/data numbers.
- **Type scale (tokens):** `--font-2xs 0.68rem`, `--font-xs 0.75`, `--font-sm 0.875`,
  `--font-md 1rem` (base), `--font-lg 1.125`, `--font-xl 1.5`, `--font-2xl 2`,
  `--font-display 3.25rem` (one focal number per card),
  `--font-hero 4.5rem` (single anchor number per surface).
- **Weights:** 400 body, 500 nav/labels, 600 section titles/eyebrows,
  700 headings + focal numbers.
- **Eyebrow pattern:** `--font-2xs`, weight 700, `text-transform: uppercase`,
  `letter-spacing: var(--tracking-eyebrow)` (0.12em). Used for all section labels.
- **Rule:** no off-scale `font-size` literals. If a size is missing, add a token.

## Color
- **Approach:** restrained + strictly semantic. Color is meaning, never decoration.
- **Surfaces (dark, default):** neutral graphite, no blue cast:
  `--bg #0b0b0c` → `--bg-card #151517` → `--bg-card-2 #1b1b1e` →
  `--bg-card-3 #252528` (a true elevation ladder). `--border` /
  `--border-strong` / `--hairline` / `--sheen` / `--spot` / `--ambient` are
  translucent neutrals.
- **Text:** `--text #fafafa`, `--text-dim #a4a4ab`, `--text-mute #8e8e96` (the
  dimmest that still clears 4.5:1 up to `--bg-card-3`).
- **Brand/state:** `--accent #3b82f6` (blue = interaction signal only: links,
  focus), `--accent-fill` (filled buttons under white text; the accent itself is
  3.7:1), `--ok #10b981`, `--warn #f59e0b`, `--bad #ef4444`.
- **Tariff bands:** `--cheap`, `--standard #6b7280`, `--peak`. Text ON a filled
  band uses `--on-cheap`, `--on-standard` (#fff dark / #0f172a light) and
  `--on-peak` (each >= 4.5:1 on its fill, per theme). Text on a state fill uses
  `--on-ok` / `--on-warn` (dark ink in the dark theme, where white is 2.5:1 on
  `--ok` and 2.1:1 on `--warn`; white in the light theme). `--neg-price` / `--neg`
  (paid-to-import) exist for the dynamic-tariff path only; never draw a negative
  lane on a banded tariff.
- **Energy domains (FIXED — never repurpose):** `--pv` (solar), `--batt`,
  `--grid`, `--house`, `--import`, `--export`, `--thermal` (heating and tank).
  When `--batt` or `--thermal` is used as TEXT, use `--batt-text` /
  `--thermal-text` (darker in the light theme).
- **Light theme:** the same neutral family, hand-tuned in `tokens.css`
  (`.theme-light`): `#f4f4f5` page, white cards, zinc text.
- **Rule:** no `var(--x, #literal)` fallbacks. Every color is a defined token.

## Spacing
- **Base unit:** 4px. Tokens `--space-1 4px` … `--space-7 48px`
  (4, 8, 12, 16, 24, 32, 48), plus `--space-0 2px` — the deliberate half-step
  for chip/badge vertical rhythm (added 2026-07-02; below it is a hairline,
  not spacing). Used 240+ times — keep it that way.
- **Density:** comfortable-to-compact; this is a dashboard, not a landing page.
- **Rule:** no ad-hoc spacing literals. The 2026-06-16 audit found ~110; the
  2026-07-02 consolidation routed them through the tokens (gaps + paddings) —
  the survivors are optical alignment values annotated in place.

## Layout
- **Approach:** one column of cards that reads top to bottom; tiles flow into a
  grid from ≥720px. `gap var(--space-3)` (12px). Everything works at 390 px.
- **Top nav:** brand, Insights, Ajustes (icon on phones, admin), clock, Admin
  pill, theme toggle. At ≤ 420 px the clock is dropped so the Admin pill and
  the theme toggle are never clipped. No Journal link in the nav.
- **Max content widths:** home `1200px`, settings `980px`. TopNav full-width sticky.
- **Cards (borderless):** `--shadow-card` = inset hairline + specular top line +
  two-layer shadow. No grey frame, no colored accent edge. Domain identity reads
  from the header icon + the focal-number tint, never the card border.
- **Radius:** `--radius-sm 6px` (buttons/inputs), `--radius 10px` (modals/tabs),
  `--radius-lg 18px` (cards/hero), `--radius-pill 999px` (pills/segmented controls).
- **Hover:** cards get a stronger shadow + the pointer highlight. They do NOT
  move (a card that slides away from a resting pointer jitters). Never a color
  flip. Buttons press to 0.97.
- **Touch:** on `pointer: coarse`, buttons, switches, nav links, the brand and
  text controls reach a 44px hit box through an invisible overlay, and text
  fields and disclosure rows a 44px min height (base.css); desktop density does
  not change. Exception: links inside running text and the footer.
- **Settings layout:** one card per group of rows (`.set-card`), rows split by a
  hairline. A setting with a picture of its own (the morning warm-up) gets its
  own card above the group's rows.
- **Morning warm-up day strip:** the commanded tank target across today. Morning
  from the three settings (pending edits preview at once, labelled as such);
  everything else from `/plan/fronts` `tank.windows`; band lane from
  `tariff.windows`. Time without data stays blank: never a default drawn as if
  it were live.
- **Fixed overlays stay outside cards:** a transformed card is a containing block, so
  modals render as siblings of the card, not inside it.
- **Focus:** 2px solid outline, 2px offset (global `:focus-visible`).
- **Mobile rule (from brief):** 50/50 rows stack to full-width; full-width charts
  stay full-width.

## Motion (with meaning)
- **Approach:** movement says something about the house or confirms an action.
  Original CSS/SVG + small hooks in `ui/src/components/motion/`; no animation
  library, no canvas, no WebGL.
- **Tokens:** `--dur-enter 420ms`, `--stagger-step 40ms`, `--dur-press 120ms`,
  `--dur-fast 140ms`, `--dur-med 220ms`, `--dur-slow 700ms`, `--dur-draw 1400ms`,
  loops `--dur-loop` (charging sheen), `--dur-wave` (tank), `--dur-ambient`;
  `--ease-entrance` (card rise, fills, now-line, settling numbers),
  `--ease-lock` (~2% overshoot: thumbs only, never a measured value).
- **What moves:** flow tracks (speed = 1.6/kW s per dot, clamped 0.45–2.4 s, set
  as `playbackRate` so the phase never jumps; reversed when energy goes into the
  device); focal numbers settle from the previous value when the displayed text
  changes (never from zero, never on an unchanged poll, never outside
  [previous, new]); the "O dia" curves draw in once and the now-line glides;
  battery sheen only while charging; tank ripple only while below target and
  heating; sliding thumbs on the nav, house mode, Hoje/Amanhã and Animações.
- **Settings and Insights:** the switch thumb travels; the active batch step
  grows and the batch bar slides in and out (hidden, and out of the tab order,
  once away); the edited-row marker grows in; the morning target and the
  measured kWh tiles settle; the day strip's fills slide to a new target; the
  energy bar draws in once; "ver mais" turns its chevron and the detail rises.
- **Live means live:** tracks (dimmed), sheen and ripple stop on stale Fox data,
  or when the cockpit poll has failed twice, or once with data 15 s old (a hung
  request is aborted after 8 s, or 30 s before the first response), and the
  "(há N min)" marker shows. A failed `/status/alerts` keeps the last chips and
  adds "Status indisponível": silence would read as healthy.
- **Not moved:** money (an in-between figure was never measured).
- **Only `transform`, `opacity`, `background-position`** (plus the one-off
  `clip-path` draw-in). No per-frame Preact re-render: a tween writes one text
  node, the pointer highlight writes two CSS variables from one listener.
- **Nothing starts hidden:** card entrance is a short rise, no fade.
- **Reduce motion:** `lib/motion.ts` is the single gate (`hem.motion`: default
  `auto` follows the OS `prefers-reduced-motion` and reacts to its changes; an
  explicit `on` / `off` wins). Under it every CSS animation and transition
  collapses (delays too) and script motion jumps to the end state. The switch is
  Settings > "Animações" (Ligadas / Auto / Desligadas): it is stored on the
  device, applies at once and never goes through the batch bar.
- **Rule:** durations come from the token scale.

## Effects
- `--shadow: 0 1px 1px /50%, 0 12px 32px /50%` (dark); `--shadow-lg` larger.
- `--glow-accent: 0 0 16px rgba(59,130,246,0.18)` — accent glow is dialed back;
  blue signals interaction, not ambient decoration.

## Non-Negotiables
1. **Neutral graphite dark default**, light theme separately tuned. Elevation ladder, not inversion.
2. **Borderless** — depth from shadow + specular, never frame borders or accent edges.
3. **No emoji** — all icons are inline SVG. (Audit found stray sun glyph / ◉ markers;
   keep purging them.)
4. **Semantic color is fixed** — the energy-domain palette above never gets
   repurposed for decoration.
5. **Info-dense, not marketing** — no hero happy-talk, no "Built for X" copy, no
   3-column icon-circle feature grids, no purple gradients, no centered-everything.
6. **Self-hosted Geist / Geist Mono** — no third-party font or asset host at
   runtime; see Typography.
7. **Performance budget (~0.2s above-fold)** trumps visual flourish. Home and
   Settings load no ECharts; charts live behind Insights "ver mais".
   Owner exception (2026-11-01, epic #897): Home may carry ONE chart, the "O dia"
   card: hand-rolled inline SVG (viewBox + `preserveAspectRatio="none"` +
   `vector-effect="non-scaling-stroke"`), no chart library, still inside the
   ~0.2 s budget. The Tarifa / Aquecer / Água lanes sit under that chart on the
   same x axis (they replace the old BandStrip table).
8. **Every number once.** A figure (grid import today, indoor temperature, vs
   fixed tariff, tau/UA/C) appears in exactly one place per screen; the other
   surfaces link to it. One number per card, with the word that explains it and
   the next event.
9. **Honest £ or no £.** Money is shown only when it is measured or computed
   from measured data (realised bill, battery arbitrage from realised kWh x band
   spread). If the data is not there, show "—" or a plain sentence, never an
   estimate dressed as a measurement and never a made-up saving.

## Decisions Log
| Date | Decision | Rationale |
|------|----------|-----------|
| 2026-06-08 | Cockpit redesign (Claude Design handoff): deep-dark elevation ladder, borderless specular cards, two-layer Tesla soft-depth, accent glow dialed back | `ui/design/cockpit-brief.md`; replace flat cards + colored accent edges |
| 2026-06-16 | `--text-mute` #6b7280 → #838b98 | Lift small-label contrast to ≈5.1:1 (WCAG AA) on cards |
| 2026-06-16 | `--thermal`, `--neg` promoted from `var(--x, literal)` fallbacks to real tokens | Kill silent hardcoded colors / fallback drift |
| 2026-06-17 | System-ui font stack kept (audit AI-tell flag overruled) | Perf + native feel on 2-vCPU box for a glanceable ops console |
| 2026-06-17 | DESIGN.md adopted as canonical spec | Stop token/scale drift; give QA something to check against |
| 2026-07-02 | `--cool` (chart-ramp cool end) + `--text-on-accent` tokens; every `var(--x, #literal)` fallback stripped (#621) | 7 fallbacks carried WRONG colors (amber/cyan mixups); light theme gained missing `--neg`/`--thermal`/`--cool` |
| 2026-07-02 | Motion sub-scale `--dur-fast/med/slow`; `--space-0 2px`; breakpoint scale documented (#595) | Converge the 52 ad-hoc durations + chip micro-spacing on tokens |
| 2026-10-28 | UI epic #879: Home/Insights/Settings v2, band strip instead of price curves, `--on-cheap/--on-standard/--on-peak` tokens, `--peak-export` removed, Journal out of the nav, Agile-era copy and ~60 dead UI files/wrappers deleted | Cosy is a 3-band tariff; the old charts were percentile-based and confusing |
| 2026-10-29 | Home: battery kW shown in the Bateria tile AND in the "Ao vivo:" balance row (accepted exception to "every number once") | Tile = battery detail (SoC, flow in words, source); row = house balance (sol / casa / bateria / rede). Owner feedback: needed to know if the battery is charging |
| 2026-11-01 | Home v3 (epic #897, owner-approved): Home may carry ONE hand-rolled SVG chart ("O dia": Hoje/Amanhã, sol, bateria %, consumo) with the BandStrip table turned into Tarifa / Aquecer / Água lanes under it; "Agora" becomes flow pills (entra / vai para); MoneyCard keeps only the money | Owner wants the day readable at a glance. Chart stays lib-free so the ~0.2 s budget holds |
| 2026-11-01 | 2026-10-29 exception retired: v3 BatteryCard shows state words; battery kW only in the Agora pills (#907) | Every number once again |
| 2026-11-01 | Home may carry per-device admin controls (Aquecimento meta/feedback, Água banho extra), always simulate → confirm, admin only — epic #897 | The owner acts on a device from the card that shows it; every write still goes through simulate → confirm → apply and never renders for the viewer |
| 2026-12-31 | Story #964: Settings and Insights on the v4 foundation; comfort meter draws the plan's exact band with the 0.3 °C tolerance as a fainter edge; `--on-ok` / `--on-warn` tokens | What is drawn matches what is said; state fills were under 4.5:1 with white text |
| 2026-12-31 | Owner decision (epic #962, story #963): Geist + Geist Mono self-hosted (replaces the system-font rule of 2026-06-17); neutral graphite surfaces; motion with meaning on Home (flow tracks, settling numbers, gauges, sliding thumbs). React Bits was the visual reference only: its licence forbids redistribution, so every effect is original code | The web app needed a real step up in its interface |

## Gap status (2026-07-02 re-audit — was "Open Gaps", 2026-06-16)
All gaps re-verified against source on 2026-07-02 (4-sweep conformity audit):
- **CLOSED** F-001 headings (#601 + #621 — cockpit outline h1→h2→h3 complete),
  F-002 chart alt-text, F-003 mobile overflow, F-004 modal focus trap,
  F-005 phantom tokens, F-006 contrast, F-007 settings aria-labels,
  F-014 color-scheme (#591/#592/#594), F-012 emoji purge (verified clean).
- **CLOSED** F-008 touch targets (#621): compact chrome controls keep their
  visual size; a `pointer: coarse` centred overlay extends every hit box to
  ≥44px (see base.css).
- **CLOSED** F-009 motion + F-011 literals (#595 consolidation, 2026-07-02):
  durations/fonts/gaps/paddings/radius routed through tokens (~170
  conversions). Residual literals are deliberate: em-relative sizes, ambient
  loop timings, hairlines, optical chart alignment, and a handful of
  sub-token badge sizes (8–9px, 27px) awaiting a design decision.
- **DOCUMENTED** F-010 breakpoints: canonical scale recorded in tokens.css
  (430 / 640 / 720 / 960·961 pair / 1024 / 1180); off-scale @media widths are
  exceptions that must justify themselves at the site.
