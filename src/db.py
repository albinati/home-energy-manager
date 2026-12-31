"""SQLite persistence for Bulletproof Energy Manager (thread-safe).

Uses stdlib sqlite3 for compatibility with APScheduler and sync device clients.
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

from .config import config

_lock = threading.RLock()

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS agile_rates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    valid_from TEXT NOT NULL,
    valid_to TEXT NOT NULL,
    value_inc_vat REAL NOT NULL,
    tariff_code TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    UNIQUE(valid_from, tariff_code)
);

CREATE TABLE IF NOT EXISTS action_schedule (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    device TEXT NOT NULL,
    action_type TEXT NOT NULL,
    params TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    restore_action_id INTEGER,
    created_at TEXT NOT NULL,
    executed_at TEXT,
    error_msg TEXT,
    overridden_by_user_at TEXT,
    FOREIGN KEY (restore_action_id) REFERENCES action_schedule(id)
);

CREATE INDEX IF NOT EXISTS idx_action_schedule_date_device    ON action_schedule(date, device, status);

CREATE TABLE IF NOT EXISTS execution_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    consumption_kwh REAL,
    agile_price_pence REAL,
    svt_shadow_price_pence REAL,
    fixed_shadow_price_pence REAL,
    cost_realised_pence REAL,
    cost_svt_shadow_pence REAL,
    cost_fixed_shadow_pence REAL,
    delta_vs_svt_pence REAL,
    delta_vs_fixed_pence REAL,
    soc_percent REAL,
    fox_mode TEXT,
    daikin_lwt_offset REAL,
    daikin_tank_temp REAL,
    daikin_tank_target REAL,
    daikin_tank_power_on INTEGER,
    daikin_powerful_mode INTEGER,
    daikin_room_temp REAL,
    daikin_outdoor_temp REAL,
    daikin_lwt REAL,
    forecast_temp_c REAL,
    forecast_solar_kw REAL,
    forecast_heating_demand REAL,
    slot_kind TEXT,
    source TEXT
);

CREATE INDEX IF NOT EXISTS idx_execution_log_ts ON execution_log(timestamp);

CREATE TABLE IF NOT EXISTS action_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    device TEXT NOT NULL,
    action TEXT NOT NULL,
    params TEXT,
    result TEXT NOT NULL,
    error_msg TEXT,
    trigger TEXT NOT NULL,
    slot_kind TEXT,
    agile_price_at_time REAL
);

CREATE INDEX IF NOT EXISTS idx_action_log_ts ON action_log(timestamp);

CREATE TABLE IF NOT EXISTS optimizer_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT NOT NULL,
    rates_count INTEGER,
    cheap_slots INTEGER,
    peak_slots INTEGER,
    standard_slots INTEGER,
    negative_slots INTEGER,
    target_vwap REAL,
    actual_agile_mean REAL,
    battery_warning INTEGER,
    strategy_summary TEXT,
    fox_schedule_uploaded INTEGER,
    daikin_actions_count INTEGER
);

CREATE TABLE IF NOT EXISTS daily_targets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL UNIQUE,
    target_vwap REAL,
    estimated_total_kwh REAL,
    estimated_cost_pence REAL,
    cheap_threshold REAL,
    peak_threshold REAL,
    forecast_min_temp_c REAL,
    forecast_max_temp_c REAL,
    forecast_total_solar_kwh REAL,
    strategy_summary TEXT
);

CREATE TABLE IF NOT EXISTS fox_schedule_state (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uploaded_at TEXT NOT NULL,
    groups_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    verified_at TEXT
);

-- Every Fox upload ATTEMPT, landed or not (#779). `fox_schedule_state` above
-- records only successes, so during a write outage it freezes at the last good
-- upload and the hardware still matches it — the drift check then reports
-- "in sync" while the inverter runs a stale plan. Prod stayed green that way
-- through a 37 h outage. This table answers the other question: what does the
-- LP currently want on the hardware, regardless of whether the write landed.
CREATE TABLE IF NOT EXISTS fox_schedule_intent (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    intended_at TEXT NOT NULL,
    groups_json TEXT NOT NULL,
    upload_ok INTEGER NOT NULL DEFAULT 0,
    error_msg TEXT
);

CREATE TABLE IF NOT EXISTS acknowledged_warnings (
    warning_key TEXT PRIMARY KEY,
    acknowledged_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS octopus_fetch_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_success_at TEXT,
    last_attempt_at TEXT,
    consecutive_failures INTEGER DEFAULT 0,
    survival_mode_since TEXT
);
INSERT OR IGNORE INTO octopus_fetch_state (id) VALUES (1);

CREATE TABLE IF NOT EXISTS meteo_forecast (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    forecast_date TEXT NOT NULL,
    slot_time TEXT NOT NULL,
    temp_c REAL,
    solar_w_m2 REAL,
    cloud_cover_pct REAL,
    UNIQUE(slot_time)
);

CREATE TABLE IF NOT EXISTS meteo_forecast_snapshot (
    forecast_fetch_at_utc TEXT PRIMARY KEY,
    source TEXT,
    model_name TEXT,
    model_version TEXT,
    raw_payload_json TEXT
);

CREATE TABLE IF NOT EXISTS meteo_forecast_value (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    forecast_fetch_at_utc TEXT NOT NULL,
    slot_time TEXT NOT NULL,
    temp_c REAL,
    solar_w_m2 REAL,
    cloud_cover_pct REAL,
    direct_pv_kw REAL,
    UNIQUE(forecast_fetch_at_utc, slot_time)
);

CREATE INDEX IF NOT EXISTS idx_meteo_forecast_value_slot
ON meteo_forecast_value(slot_time);

CREATE INDEX IF NOT EXISTS idx_meteo_forecast_value_fetch
ON meteo_forecast_value(forecast_fetch_at_utc);

CREATE TABLE IF NOT EXISTS meteo_forecast_latest_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    forecast_fetch_at_utc TEXT
);
INSERT OR IGNORE INTO meteo_forecast_latest_state (id, forecast_fetch_at_utc) VALUES (1, NULL);

CREATE TABLE IF NOT EXISTS api_call_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor TEXT NOT NULL,
    kind TEXT NOT NULL,
    ts_utc REAL NOT NULL,
    ok INTEGER NOT NULL DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_api_call_log_vendor_ts ON api_call_log(vendor, ts_utc);

CREATE TABLE IF NOT EXISTS notification_routes (
    alert_type TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    severity TEXT NOT NULL DEFAULT 'reports',
    target_override TEXT,
    channel_override TEXT,
    silent INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS plan_consent (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id     TEXT NOT NULL UNIQUE,
    plan_date   TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending_approval',
    proposed_at REAL NOT NULL,
    approved_at REAL,
    rejected_at REAL,
    expires_at  REAL NOT NULL,
    summary     TEXT,
    plan_hash   TEXT,
    last_notified_at REAL,
    created_at  REAL NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE INDEX IF NOT EXISTS idx_plan_consent_date ON plan_consent(plan_date, status);

CREATE TABLE IF NOT EXISTS calendar_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    calendar_id TEXT NOT NULL,
    plan_date TEXT NOT NULL,
    slot_start_utc TEXT NOT NULL,
    slot_end_utc TEXT NOT NULL,
    tier TEXT NOT NULL,
    price_min REAL NOT NULL,
    price_max REAL NOT NULL,
    price_mean REAL NOT NULL,
    google_event_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(calendar_id, slot_start_utc)
);

CREATE INDEX IF NOT EXISTS idx_calendar_events_date ON calendar_events(calendar_id, plan_date);

CREATE TABLE IF NOT EXISTS dispatch_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    slot_time_utc TEXT NOT NULL,
    lp_kind TEXT NOT NULL,
    dispatched_kind TEXT NOT NULL,
    committed INTEGER NOT NULL,
    reason TEXT NOT NULL,
    scen_optimistic_exp_kwh REAL,
    scen_nominal_exp_kwh REAL,
    scen_pessimistic_exp_kwh REAL,
    export_price_p_kwh REAL,
    refill_price_p_kwh REAL,
    economic_margin_p_kwh REAL,
    outgoing_rate_percentile REAL,  -- #274: where the slot's Outgoing rate sat in the LP horizon (0=lowest, 100=highest)
    created_at TEXT NOT NULL,
    UNIQUE(run_id, slot_time_utc)
);

CREATE INDEX IF NOT EXISTS idx_dispatch_decisions_run ON dispatch_decisions(run_id);
CREATE INDEX IF NOT EXISTS idx_dispatch_decisions_slot ON dispatch_decisions(slot_time_utc);

CREATE TABLE IF NOT EXISTS scenario_solve_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    nominal_run_id INTEGER NOT NULL,
    scenario_kind TEXT NOT NULL,         -- 'optimistic' | 'nominal' | 'pessimistic'
    lp_status TEXT NOT NULL,
    objective_pence REAL,
    perturbation_temp_delta_c REAL NOT NULL,
    perturbation_load_factor REAL NOT NULL,
    perturbation_pv_factor REAL,          -- NULL on pre-2026-07 rows (= 1.0, no PV perturbation)
    peak_export_slot_count INTEGER,
    duration_ms INTEGER,
    error TEXT,
    solved_at TEXT NOT NULL,
    UNIQUE(batch_id, scenario_kind)
);

CREATE INDEX IF NOT EXISTS idx_scenario_solve_log_batch ON scenario_solve_log(batch_id);
CREATE INDEX IF NOT EXISTS idx_scenario_solve_log_run ON scenario_solve_log(nominal_run_id);

CREATE TABLE IF NOT EXISTS forecast_skill_log (
    date_utc TEXT NOT NULL,
    hour_of_day INTEGER NOT NULL CHECK(hour_of_day >= 0 AND hour_of_day < 24),
    predicted_temp_c REAL,
    actual_temp_c REAL,
    predicted_pv_kwh REAL,
    actual_pv_kwh REAL,
    predicted_load_kwh REAL,
    actual_load_kwh REAL,
    built_at_utc TEXT NOT NULL,
    PRIMARY KEY (date_utc, hour_of_day)
);

CREATE INDEX IF NOT EXISTS idx_forecast_skill_log_date ON forecast_skill_log(date_utc);

-- daikin_lwt_kw_calibration: rolling regression of observed kwh_heating against
-- the integral of (LWT(t_outdoor) - 18) over each day. Replaces the hardcoded
-- _KW_PER_DEGC_LWT in src/physics.py with a per-installation calibrated value.
-- Single-row table (id = 1, INSERT OR REPLACE). Loader falls back to the
-- module default when the row is missing or k is outside safety bounds.
CREATE TABLE IF NOT EXISTS daikin_lwt_kw_calibration (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    k_per_degc REAL NOT NULL,
    samples INTEGER NOT NULL,
    window_days INTEGER NOT NULL,
    rmse_kwh REAL,
    bias_kwh REAL,
    computed_at TEXT NOT NULL
);

-- #832 weekly fine-tuning review: SUGGESTIONS ONLY (nothing here is ever applied).
CREATE TABLE IF NOT EXISTS tuning_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    built_at_utc TEXT NOT NULL,
    week_start TEXT NOT NULL,
    key TEXT NOT NULL,
    current_value TEXT,
    suggested_value TEXT,
    delta_pence_per_week REAL,
    delta_comfort_hours REAL,
    verdict TEXT NOT NULL,
    payload_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_tuning_suggestions_week ON tuning_suggestions(week_start, built_at_utc);

-- #876 closed-loop auto-tune change ledger (story 1: ledger only; see src/auto_tune.py).
CREATE TABLE IF NOT EXISTS auto_tune_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT NOT NULL,
    source TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    baseline_json TEXT,
    status TEXT NOT NULL,
    evaluated_at TEXT,
    evidence_json TEXT,
    frozen_until TEXT,
    note TEXT,
    intent TEXT
);
CREATE INDEX IF NOT EXISTS idx_auto_tune_changes_key ON auto_tune_changes(key, applied_at);
"""


def _db_path() -> Path:
    return Path(config.DB_PATH).expanduser().resolve()


def get_connection() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate_schema(conn: sqlite3.Connection) -> None:
    cur = conn.execute("PRAGMA table_info(octopus_fetch_state)")
    cols = {str(r[1]) for r in cur.fetchall()}
    if "failure_streak_started_at" not in cols:
        conn.execute(
            "ALTER TABLE octopus_fetch_state ADD COLUMN failure_streak_started_at TEXT"
        )

    # #714 units fix (2026-07-15): the shadow's delta covers the whole ~48h horizon;
    # the gate normalises it per day. The table shipped hours earlier without the
    # column, so prod needs the ALTER (NULL on old rows → the gate assumes 2.0 days,
    # the conservative read for a 48h horizon).
    cur = conn.execute("PRAGMA table_info(dhw_lp_shadow_log)")
    shadow_cols = {str(r[1]) for r in cur.fetchall()}
    if shadow_cols and "horizon_days" not in shadow_cols:
        conn.execute("ALTER TABLE dhw_lp_shadow_log ADD COLUMN horizon_days REAL")
    if shadow_cols and "terminal_credit_p" not in shadow_cols:
        conn.execute("ALTER TABLE dhw_lp_shadow_log ADD COLUMN terminal_credit_p REAL")

    # #795 (2026-08-23) — record how COMPLETE the Octopus fetch was when the
    # daily-meter row was written, so "was this day published?" is a recorded
    # fact instead of a threshold re-applied at read time. The old proxy was
    # `import_kwh >= 0.5`, which discards genuinely low-import days: prod
    # imported 0.257-0.354 kWh/day on 2026-08-19..21 (Fox agreed) and three
    # real days were dropped. NULL on pre-migration rows keeps the legacy
    # reading, so the 2026-05-09..20 garbage rows stay excluded.
    odm_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(octopus_daily_meter)")}
    if odm_cols and "slots_fetched" not in odm_cols:
        conn.execute("ALTER TABLE octopus_daily_meter ADD COLUMN slots_fetched INTEGER")
    if odm_cols and "slots_expected" not in odm_cols:
        conn.execute("ALTER TABLE octopus_daily_meter ADD COLUMN slots_expected INTEGER")

    # 2026-07-02 LP audit — side scenarios now perturb PV too; record the factor
    # so scenario_solve_log rows stay auditable. NULL on pre-migration rows = 1.0.
    ssl_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(scenario_solve_log)")}
    if ssl_cols and "perturbation_pv_factor" not in ssl_cols:
        conn.execute("ALTER TABLE scenario_solve_log ADD COLUMN perturbation_pv_factor REAL")

    # 2026-07-24 (#762) — record the PV ceiling in force when the slot was
    # committed, so `compute_pv_recent_bias_by_hour` can tell a censored
    # (clipped) forecast from a genuine one instead of reconstructing it from
    # today's rail. NULL on pre-migration rows means "unknown", and those rows
    # are excluded from bias training: they span the era when the ceiling bound
    # on 41 % of midday slots, so their error signal cannot be trusted.
    pel_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(pv_error_log)")}
    if pel_cols and "ceiling_kwh" not in pel_cols:
        conn.execute("ALTER TABLE pv_error_log ADD COLUMN ceiling_kwh REAL")

    # Phase 4.3: user-override marker on action_schedule rows.
    cur = conn.execute("PRAGMA table_info(action_schedule)")
    as_cols = {str(r[1]) for r in cur.fetchall()}
    if "overridden_by_user_at" not in as_cols:
        conn.execute("ALTER TABLE action_schedule ADD COLUMN overridden_by_user_at TEXT")
    # #901: at most ONE live "Banho extra hoje" row (active = holding or restore
    # still pending), enforced by the DB, not by a check-then-insert race.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_action_schedule_one_user_boost "
        "ON action_schedule(action_type) "
        "WHERE action_type = 'tank_user_boost' AND status = 'active'"
    )

    # V2: meteo_forecast (may already exist via SCHEMA constant)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS meteo_forecast (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            forecast_date TEXT NOT NULL,
            slot_time TEXT NOT NULL,
            temp_c REAL,
            solar_w_m2 REAL,
            UNIQUE(slot_time)
        )"""
    )
    # PR #232: cloud-aware PV calibration needs cloud_cover_pct on the live
    # meteo_forecast rows. Older DBs predate this column.
    cur = conn.execute("PRAGMA table_info(meteo_forecast)")
    mf_cols = {str(r[1]) for r in cur.fetchall()}
    if "cloud_cover_pct" not in mf_cols:
        conn.execute("ALTER TABLE meteo_forecast ADD COLUMN cloud_cover_pct REAL")
    # V2 cleanup: pnl_execution_log was a never-populated stale schema (helper
    # functions existed but had zero call sites). Drop it on existing prod DBs.
    conn.execute("DROP TABLE IF EXISTS pnl_execution_log")
    # occupancy_settings — superseded by runtime_settings + presence_periods.
    # No call site since the runtime-settings refactor; drop on existing DBs.
    conn.execute("DROP TABLE IF EXISTS occupancy_settings")

    # V3: fox_energy_daily — actual daily PV, load, import, export from Fox ESS
    conn.execute(
        """CREATE TABLE IF NOT EXISTS fox_energy_daily (
            date TEXT PRIMARY KEY,
            solar_kwh REAL,
            load_kwh REAL,
            import_kwh REAL,
            export_kwh REAL,
            charge_kwh REAL,
            discharge_kwh REAL,
            fetched_at TEXT NOT NULL
        )"""
    )

    # Phase A (#306 follow-up): cache Octopus's smart-meter daily totals
    # alongside the Fox CT-clamp totals so the daily brief can surface a
    # side-by-side audit line (Fox vs meter divergence). Populated by the
    # nightly consumption backfill cron right after V13's half-hour backfill.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS octopus_daily_meter (
            date TEXT PRIMARY KEY,
            import_kwh REAL,
            export_kwh REAL,
            fetched_at TEXT NOT NULL,
            slots_fetched INTEGER,
            slots_expected INTEGER
        )"""
    )

    # V10.2: daikin_consumption_daily — per-day heat-pump energy attribution.
    # Source: 'onecta' (preferred) when Onecta consumption endpoint returns
    # the day, 'telemetry_integral' when computed from daikin_telemetry rows
    # via physics, 'unknown' for legacy rows. Never used for today's row
    # (today is computed live from physics + Fox load).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daikin_consumption_daily (
            date TEXT PRIMARY KEY,
            kwh_total REAL,
            kwh_heating REAL,
            kwh_dhw REAL,
            cop_daily REAL,
            source TEXT NOT NULL DEFAULT 'unknown',
            fetched_at TEXT NOT NULL
        )"""
    )

    # 2-hourly Daikin consumption (#238). The Onecta API exposes
    # ``consumptionData.value.electrical.<mode>.d`` as a 24-element array =
    # 12 yesterday + 12 today (2-hour buckets). bucket_idx 0 = 00:00–02:00,
    # bucket_idx 11 = 22:00–24:00, both anchored to the user's local TZ.
    # Already in the cached /gateway-devices payload — zero extra Daikin quota.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daikin_consumption_2hourly (
            date TEXT NOT NULL,
            bucket_idx INTEGER NOT NULL CHECK (bucket_idx BETWEEN 0 AND 11),
            kwh_total REAL,
            kwh_heating REAL,
            kwh_dhw REAL,
            source TEXT NOT NULL DEFAULT 'unknown',
            fetched_at TEXT NOT NULL,
            PRIMARY KEY (date, bucket_idx)
        )"""
    )

    # V4: fox_realtime_snapshot — single-row live telemetry for MPC seeding
    conn.execute(
        """CREATE TABLE IF NOT EXISTS fox_realtime_snapshot (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            captured_at TEXT NOT NULL,
            soc_pct REAL,
            solar_power_kw REAL,
            load_power_kw REAL
        )"""
    )

    # V5: api_call_log — per-vendor HTTP call counter for quota management
    conn.execute(
        """CREATE TABLE IF NOT EXISTS api_call_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor TEXT NOT NULL,
            kind TEXT NOT NULL,
            ts_utc REAL NOT NULL,
            ok INTEGER NOT NULL DEFAULT 1
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_api_call_log_vendor_ts ON api_call_log(vendor, ts_utc)"
    )

    # V6: notification_routes — per-AlertType routing config, settable via MCP at runtime
    conn.execute(
        """CREATE TABLE IF NOT EXISTS notification_routes (
            alert_type TEXT PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 1,
            severity TEXT NOT NULL DEFAULT 'reports',
            target_override TEXT,
            channel_override TEXT,
            silent INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL DEFAULT (strftime('%s','now'))
        )"""
    )
    # Seed default routes (INSERT OR IGNORE so user overrides survive migrations)
    _NOTIFICATION_DEFAULTS = [
        # (alert_type,          severity,   silent)
        ("risk_alert",          "critical", 0),
        ("critical_error",      "critical", 0),
        ("peak_window_start",   "critical", 0),
        ("cheap_window_start",  "critical", 0),
        ("morning_report",      "reports",  0),
        ("daily_pnl",           "reports",  0),
        ("strategy_update",     "reports",  1),
        ("action_confirmation", "reports",  1),
        # 2026-07-01 (#611 review follow-up): seed rows for types that predated
        # this list or were added without one. Without a row the env fallback
        # still DELIVERS, but severity defaults to 'reports' (wrong channel if
        # a critical target override is ever configured) and the type can't be
        # muted/routed via notification_routes. INSERT OR IGNORE → any user
        # overrides survive.
        ("lp_failure",            "critical", 0),
        ("lp_health_regression",  "critical", 0),
        ("guests_mode_suggested", "reports",  0),
        ("dhw_bias_enable_ready", "reports",  0),
        ("tuning_review",         "reports",  1),  # silent push (pull-first)
        ("auto_tune",             "reports",  0),  # #876 s2: automatic setting change - audible
        # 2026-07-28 — comfort/actuation divergence. Both are ACTIONABLE (the
        # user has to decide something), so they must not land in the muted
        # FYI bucket alongside the digests.
        ("tank_target_divergence", "critical", 0),
        # 2026-08-08 (#784) — actuation wedged. CRITICAL by construction: this is
        # the alert whose absence let two multi-day outages run unnoticed.
        ("actuation_stale",        "critical", 0),
        # #931 -- solve ran with no PV source at all. Own route, enabled (the
        # generic risk_alert route is muted on prod by owner choice).
        ("pv_forecast_degraded",   "critical", 0),
        # #941 -- hardware command still failing after HEM's retry/recovery.
        ("command_failed",         "critical", 0),
    ]
    for _at, _sev, _sil in _NOTIFICATION_DEFAULTS:
        conn.execute(
            """INSERT OR IGNORE INTO notification_routes
               (alert_type, enabled, severity, silent)
               VALUES (?, 1, ?, ?)""",
            (_at, _sev, _sil),
        )
    # #939 -- morning_tank_cold is record-only by default (owner: no push). Seeded
    # DISABLED; INSERT OR IGNORE so an existing row (any prod override) is never touched.
    conn.execute(
        """INSERT OR IGNORE INTO notification_routes
           (alert_type, enabled, severity, silent)
           VALUES ('morning_tank_cold', 0, 'critical', 0)"""
    )

    # V7: plan_consent — holds proposed plans until the user approves/rejects via MCP
    conn.execute(
        """CREATE TABLE IF NOT EXISTS plan_consent (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            plan_id     TEXT NOT NULL UNIQUE,
            plan_date   TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'pending_approval',
            proposed_at REAL NOT NULL,
            approved_at REAL,
            rejected_at REAL,
            expires_at  REAL NOT NULL,
            summary     TEXT,
            plan_hash   TEXT,
            last_notified_at REAL,
            created_at  REAL NOT NULL DEFAULT (strftime('%s','now'))
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_plan_consent_date ON plan_consent(plan_date, status)"
    )
    # V8: add plan_hash column if missing (existing DBs from V7)
    cur = conn.execute("PRAGMA table_info(plan_consent)")
    pc_cols = {str(r[1]) for r in cur.fetchall()}
    if "plan_hash" not in pc_cols:
        conn.execute("ALTER TABLE plan_consent ADD COLUMN plan_hash TEXT")
    # Seed plan_proposed notification route (critical, audible)
    conn.execute(
        """INSERT OR IGNORE INTO notification_routes
           (alert_type, enabled, severity, silent)
           VALUES ('plan_proposed', 1, 'critical', 0)"""
    )

    # V9: daikin_telemetry — physics-estimator seed + live-fetch audit trail (#55)
    # NOTE: fetched_at is REAL Unix epoch seconds (intentional asymmetry vs the
    # rest of the schema, which uses ISO strings). Productive consumers
    # (estimator.seed_age, service.py rate calcs) need sub-second math; parsing
    # ISO strings on every call would be ~100× slower with no behaviour gain.
    # For human / ad-hoc queries that expect ISO, use the read-only view
    # ``daikin_telemetry_iso`` (defined later in _migrate_schema). Don't write
    # `WHERE fetched_at LIKE 'YYYY-MM-DD%'` — it silently returns 0 rows.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daikin_telemetry (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fetched_at REAL NOT NULL,
            source TEXT NOT NULL,
            tank_temp_c REAL,
            indoor_temp_c REAL,
            outdoor_temp_c REAL,
            tank_target_c REAL,
            lwt_actual_c REAL,
            mode TEXT,
            weather_regulation INTEGER
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_daikin_telemetry_source_ts ON daikin_telemetry(source, fetched_at DESC)"
    )

    # #880: per-sample device on/off + Onecta holiday flags (nullable; NULL = unknown
    # -> the telemetry integral keeps the weather-curve model, bit-for-bit pre-#880).
    dt_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(daikin_telemetry)")}
    for _c in ("is_on", "tank_on", "holiday_active", "tank_holiday_active"):
        if dt_cols and _c not in dt_cols:
            conn.execute(f"ALTER TABLE daikin_telemetry ADD COLUMN {_c} INTEGER")

    # V10: runtime_settings — user-editable tunables that take effect without restart (#52)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS runtime_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )

    # V11: durable LP snapshots (cockpit History replay).
    #
    # lp_solution_snapshot holds the per-slot decision vector of each solve so
    # the History view can render "what the LP decided" for any past run.
    # lp_inputs_snapshot holds the scalar inputs + JSON-encoded base_load and
    # config snapshot that fed that solve.
    # Both reference optimizer_log.id as run_id (optimizer_log is written after
    # every successful _run_optimizer_lp with lastrowid returned).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS lp_solution_snapshot (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id          INTEGER NOT NULL,
            slot_index      INTEGER NOT NULL,
            slot_time_utc   TEXT NOT NULL,
            price_p         REAL,
            import_kwh      REAL,
            export_kwh      REAL,
            charge_kwh      REAL,
            discharge_kwh   REAL,
            pv_use_kwh      REAL,
            pv_curtail_kwh  REAL,
            pv_forecast_kwh REAL,
            dhw_kwh         REAL,
            space_kwh       REAL,
            soc_kwh         REAL,
            tank_temp_c     REAL,
            indoor_temp_c   REAL,
            outdoor_temp_c  REAL,
            lwt_offset_c    REAL,
            UNIQUE(run_id, slot_index)
        )"""
    )
    # Additive migration for existing DBs: pv_forecast_kwh = the calibrated
    # per-slot PV-generation forecast the LP committed to (lets the UI show the
    # frozen "committed plan" line distinct from the live forecast). Mirrors the
    # PRAGMA/ALTER idiom used elsewhere in init_db (e.g. meteo_forecast_value).
    lss_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(lp_solution_snapshot)")}
    if "pv_forecast_kwh" not in lss_cols:
        conn.execute("ALTER TABLE lp_solution_snapshot ADD COLUMN pv_forecast_kwh REAL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lp_solution_snapshot_run ON lp_solution_snapshot(run_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lp_solution_snapshot_slot ON lp_solution_snapshot(slot_time_utc)"
    )

    conn.execute(
        """CREATE TABLE IF NOT EXISTS lp_inputs_snapshot (
            run_id                   INTEGER PRIMARY KEY,
            run_at_utc               TEXT NOT NULL,
            plan_date                TEXT,
            horizon_hours            INTEGER,
            soc_initial_kwh          REAL,
            tank_initial_c           REAL,
            indoor_initial_c         REAL,
            soc_source               TEXT,
            tank_source              TEXT,
            indoor_source            TEXT,
            base_load_json           TEXT,
            micro_climate_offset_c   REAL,
            forecast_fetch_at_utc    TEXT,
            exogenous_snapshot_json  TEXT,
            config_snapshot_json     TEXT,
            price_quantize_p         REAL,
            peak_threshold_p         REAL,
            cheap_threshold_p        REAL,
            daikin_control_mode      TEXT,
            optimization_preset      TEXT,
            energy_strategy_mode     TEXT,
            lp_status                TEXT
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lp_inputs_snapshot_plan_date ON lp_inputs_snapshot(plan_date)"
    )

    # 2026-05-21: lp_failure_log — append-only audit log of every LP solver
    # failure (Infeasible status, CBC crash, Python exception). The defensive
    # hold-previous-schedule path keeps prod safe; this table is for
    # investigation. Notifier rate-limits the per-failure alert; this table
    # is the full history.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS lp_failure_log (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            run_at_utc          TEXT NOT NULL,
            plan_date           TEXT,
            error_class         TEXT NOT NULL,
            error_msg           TEXT,
            stacktrace          TEXT,
            lp_inputs_run_id    INTEGER,
            resolved_at_utc     TEXT,
            FOREIGN KEY (lp_inputs_run_id) REFERENCES lp_inputs_snapshot(run_id)
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lp_failure_log_run_at ON lp_failure_log(run_at_utc DESC)"
    )

    # V11b: meteo_forecast_history — append-only audit log of every forecast
    # fetch. The existing meteo_forecast table is latest-per-slot (overwrites on
    # UNIQUE(slot_time)) so heartbeat + LP reads stay simple; this companion
    # table preserves the full fetch history so the cockpit can show "what did
    # the LP think the weather would be on date D when it ran at 10:00?".
    conn.execute(
        """CREATE TABLE IF NOT EXISTS meteo_forecast_history (
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            forecast_fetch_at_utc TEXT NOT NULL,
            slot_time             TEXT NOT NULL,
            temp_c                REAL,
            solar_w_m2            REAL,
            UNIQUE(forecast_fetch_at_utc, slot_time)
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_meteo_forecast_history_slot ON meteo_forecast_history(slot_time)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_meteo_forecast_history_fetch ON meteo_forecast_history(forecast_fetch_at_utc)"
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS meteo_forecast_snapshot (
            forecast_fetch_at_utc TEXT PRIMARY KEY,
            source TEXT,
            model_name TEXT,
            model_version TEXT,
            raw_payload_json TEXT
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS meteo_forecast_value (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            forecast_fetch_at_utc TEXT NOT NULL,
            slot_time TEXT NOT NULL,
            temp_c REAL,
            solar_w_m2 REAL,
            cloud_cover_pct REAL,
            direct_pv_kw REAL,
            UNIQUE(forecast_fetch_at_utc, slot_time)
        )"""
    )
    cur = conn.execute("PRAGMA table_info(meteo_forecast_value)")
    mfv_cols = {str(r[1]) for r in cur.fetchall()}
    if "direct_pv_kw" not in mfv_cols:
        conn.execute("ALTER TABLE meteo_forecast_value ADD COLUMN direct_pv_kw REAL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_meteo_forecast_value_slot ON meteo_forecast_value(slot_time)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_meteo_forecast_value_fetch ON meteo_forecast_value(forecast_fetch_at_utc)"
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS meteo_forecast_latest_state (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            forecast_fetch_at_utc TEXT
        )"""
    )
    conn.execute(
        "INSERT OR IGNORE INTO meteo_forecast_latest_state (id, forecast_fetch_at_utc) VALUES (1, NULL)"
    )

    # V11c: config_audit — append-only log of runtime_settings changes so a
    # past plan can always be explained even if a tunable was changed later.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS config_audit (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            key            TEXT NOT NULL,
            value          TEXT,
            op             TEXT NOT NULL,
            actor          TEXT,
            changed_at_utc TEXT NOT NULL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_config_audit_key_ts ON config_audit(key, changed_at_utc DESC)"
    )

    # V12: action_log duration tracking. Existing ``timestamp`` is still the
    # "when this row was written" column; new ``started_at`` + ``completed_at``
    # + ``duration_ms`` are populated only by the log_action_timed() path so
    # the cockpit can show "propose_optimization_plan ran 1.23s ago, took
    # 312ms". ``actor`` captures who fired the action (mcp / api / heartbeat
    # / optimizer). Nullable so legacy rows + the fast-path log_action stay
    # compatible.
    cur = conn.execute("PRAGMA table_info(action_log)")
    al_cols = {str(r[1]) for r in cur.fetchall()}
    for col, typ in (
        ("started_at", "TEXT"),
        ("completed_at", "TEXT"),
        ("duration_ms", "INTEGER"),
        ("actor", "TEXT"),
    ):
        if col not in al_cols:
            conn.execute(f"ALTER TABLE action_log ADD COLUMN {col} {typ}")

    # #876 story 3: why the change was made (saving | trade_off | comfort_up | comfort_down | learned).
    cur = conn.execute("PRAGMA table_info(auto_tune_changes)")
    if "intent" not in {str(r[1]) for r in cur.fetchall()}:
        conn.execute("ALTER TABLE auto_tune_changes ADD COLUMN intent TEXT")

    # V13: plan_consent.last_notified_at — time of last Telegram/Discord ping
    # for this plan_date. Used by _write_plan_consent to debounce notifications
    # so MPC re-plans don't spam the user when the plan hash changes frequently.
    # Unrelated to proposed_at (which tracks when the optimizer last upserted).
    cur = conn.execute("PRAGMA table_info(plan_consent)")
    pc_cols_v13 = {str(r[1]) for r in cur.fetchall()}
    if "last_notified_at" not in pc_cols_v13:
        conn.execute("ALTER TABLE plan_consent ADD COLUMN last_notified_at REAL")

    # V14: agile_export_rates — Octopus Outgoing Agile half-hourly tariff. Mirrors
    # agile_rates schema 1:1 so the LP can treat export pricing as time-varying just
    # like import. Without this, the LP previously used a flat EXPORT_RATE_PENCE
    # constant and missed the ±20p/kWh swings in Outgoing Agile (peak hours pay much
    # more than overnight, which inverts the optimal export-vs-store trade-off
    # depending on the slot).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS agile_export_rates (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            valid_from      TEXT NOT NULL,
            valid_to        TEXT NOT NULL,
            value_inc_vat   REAL NOT NULL,
            tariff_code     TEXT NOT NULL,
            fetched_at      TEXT NOT NULL,
            UNIQUE(valid_from, tariff_code)
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_agile_export_rates_valid_from ON agile_export_rates(valid_from)"
    )

    # V14: pv_realtime_history — append-only per-sample telemetry for PV
    # calibration analysis. Backfilled from Fox CSV exports (5-min) and topped
    # up forward by bulletproof_pv_telemetry_job (30-min default). Columns
    # mirror the Fox webapp exports + heartbeat realtime so both sources can
    # populate the same table; ``source`` distinguishes them.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pv_realtime_history (
            captured_at            TEXT PRIMARY KEY,
            solar_power_kw         REAL,
            soc_pct                REAL,
            load_power_kw          REAL,
            grid_import_kw         REAL,
            grid_export_kw         REAL,
            battery_charge_kw      REAL,
            battery_discharge_kw   REAL,
            source                 TEXT NOT NULL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pv_rt_hist_time ON pv_realtime_history(captured_at)"
    )

    # V15: pv_calibration_hourly — cached per-hour-of-day PV calibration factors.
    # Recomputed by ``compute_pv_calibration_hourly_table`` (daily cron + on-demand).
    # The LP reads from this table on every solve; falls back to the flat
    # ``compute_pv_calibration_factor`` when the table is empty (cold start, < 7 days
    # of telemetry, etc).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pv_calibration_hourly (
            hour_utc        INTEGER PRIMARY KEY CHECK(hour_utc >= 0 AND hour_utc < 24),
            factor          REAL NOT NULL,
            samples         INTEGER NOT NULL,
            window_days     INTEGER NOT NULL,
            computed_at     TEXT NOT NULL
        )"""
    )

    # V16 (PR #232): pv_calibration_hourly_cloud — sister table that splits
    # the per-hour factor by cloud-cover bucket. Captures the "sunny day vs
    # cloudy day" first-order signal that the per-hour table averages out.
    # Buckets:
    #   0 = clear     (cloud_cover_pct in [0, 25))
    #   1 = partly    (cloud_cover_pct in [25, 50))
    #   2 = mostly    (cloud_cover_pct in [50, 75))
    #   3 = overcast  (cloud_cover_pct in [75, 100])
    # When (hour, bucket) has too few samples, callers fall back to the
    # per-hour table; when even that is empty, flat compute_pv_calibration_factor.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pv_calibration_hourly_cloud (
            hour_utc        INTEGER NOT NULL CHECK(hour_utc >= 0 AND hour_utc < 24),
            cloud_bucket    INTEGER NOT NULL CHECK(cloud_bucket >= 0 AND cloud_bucket < 4),
            factor          REAL NOT NULL,
            samples         INTEGER NOT NULL,
            window_days     INTEGER NOT NULL,
            computed_at     TEXT NOT NULL,
            PRIMARY KEY (hour_utc, cloud_bucket)
        )"""
    )

    # PR L3 (2026-05-24): pv_calibration_3d — 3-dimensional table that adds
    # solar elevation as a binning dimension on top of (hour, cloud_bucket).
    # Separates winter-noon (elev ~10°) from summer-noon (elev ~60°) which
    # the 2D table averages together → masks structurally-different bias
    # patterns (angle-of-incidence + obstruction-shadow geometry both
    # depend on sun position, not just clock hour). Lookup chain:
    # 3d → 2d → 1d → flat.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pv_calibration_3d (
            hour_utc        INTEGER NOT NULL CHECK(hour_utc >= 0 AND hour_utc < 24),
            cloud_bucket    INTEGER NOT NULL CHECK(cloud_bucket >= 0 AND cloud_bucket < 4),
            elevation_bucket INTEGER NOT NULL CHECK(elevation_bucket >= 0 AND elevation_bucket < 5),
            factor          REAL NOT NULL,
            samples         INTEGER NOT NULL,
            window_days     INTEGER NOT NULL,
            computed_at     TEXT NOT NULL,
            PRIMARY KEY (hour_utc, cloud_bucket, elevation_bucket)
        )"""
    )

    # #486: pv_recent_bias — adaptive closed-loop corrector. Per UTC hour, the
    # damped recency-weighted mean of actual/forecast from ``pv_error_log``
    # (the COMMITTED forecast's own realised error). Applied as a final nudge
    # on the day-ahead PV forecast; self-converges as the error shrinks.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pv_recent_bias (
            hour_utc        INTEGER PRIMARY KEY CHECK(hour_utc >= 0 AND hour_utc < 24),
            factor          REAL NOT NULL,
            raw_ratio       REAL,
            samples         INTEGER NOT NULL,
            computed_at     TEXT NOT NULL
        )"""
    )

    # Phase-2 load corrector — ADDITIVE per-LOCAL-hour correction (kWh/slot) on
    # the residual base-load forecast, from the damped recency-weighted mean
    # (actual − committed_forecast) in load_error_log. Refreshed nightly; only
    # APPLIED to the LP when LOAD_RECENT_BIAS_ENABLED.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS load_recent_bias (
            hour_local      INTEGER PRIMARY KEY CHECK(hour_local >= 0 AND hour_local < 24),
            bias_kwh        REAL NOT NULL,
            raw_bias_kwh    REAL,
            samples         INTEGER NOT NULL,
            computed_at     TEXT NOT NULL
        )"""
    )

    # DHW bucket-bias corrector — MULTIPLICATIVE per-LOCAL-2h-bucket factor on
    # the pinned DHW forecast, from the damped recency-weighted ratio-of-sums
    # (actual/forecast) in dhw_error_log. Shape-only: application normalizes by
    # the mode's nominal bucket shares so the daily total (the auto-scale's
    # job) is preserved. Refreshed nightly; only APPLIED to the forecast when
    # DHW_BUCKET_BIAS_ENABLED.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS dhw_bucket_bias (
            bucket_idx      INTEGER PRIMARY KEY CHECK(bucket_idx BETWEEN 0 AND 11),
            factor          REAL NOT NULL,
            raw_ratio       REAL,
            samples         INTEGER NOT NULL,
            days            INTEGER,
            computed_at     TEXT NOT NULL
        )"""
    )

    # Winter thermal #540 W1 — indoor temperature ingestion. The Altherma has no
    # room stat (daikin_room_temp is 100% NULL), so the house's indoor temp has
    # never been measured. This is the pipe the user's room sensors push into;
    # multi-room from day one. Idempotent on (captured_at, room). Read by the LP
    # initial state + the dispatch comfort guard (no-op until fresh rows arrive)
    # and, later, the W2 thermal learner.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS room_temperature_history (
            captured_at TEXT NOT NULL,
            room        TEXT NOT NULL DEFAULT 'home',
            temp_c      REAL NOT NULL,
            source      TEXT,
            quality     TEXT,
            PRIMARY KEY (captured_at, room)
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_room_temp_captured ON room_temperature_history(captured_at)"
    )
    # WARM tier (#540): permanent 15-min rollup of indoor readings. Tiny
    # (~4/h/room forever), kept after the raw is pruned, so the UI can draw
    # long-term indoor trends without unzipping the cold archive.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS room_temperature_rollup_15min (
            bucket_utc TEXT NOT NULL,
            room       TEXT NOT NULL DEFAULT 'home',
            mean_c     REAL NOT NULL,
            min_c      REAL NOT NULL,
            max_c      REAL NOT NULL,
            n          INTEGER NOT NULL,
            PRIMARY KEY (bucket_utc, room)
        )"""
    )

    # #833 — owner comfort feedback (cold/ok/hot) with the context at that moment,
    # plus a tiny kv table (Telegram getUpdates offset must survive restarts).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS comfort_feedback (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            at_utc         TEXT NOT NULL,
            source         TEXT NOT NULL,
            verdict        TEXT NOT NULL,
            room           TEXT,
            note           TEXT,
            indoor_c       REAL,
            rooms_json     TEXT,
            outdoor_c      REAL,
            lwt_offset_c   REAL,
            band           TEXT,
            lwt_source     TEXT,
            created_at_utc TEXT NOT NULL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_comfort_feedback_at ON comfort_feedback(at_utc)"
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS kv_state (
            key        TEXT PRIMARY KEY,
            value      TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )"""
    )

    # #540 W1c — full per-device sensor log. room_temperature_history keeps ONLY
    # temp_c (what the LP/thermal model needs); this table is the lossless audit
    # of EVERYTHING a device sends (humidity, pressure, a 2nd temperature, MAC,
    # device_id, …). Typed columns for the known/queryable metrics + payload_json
    # for anything else, so a new sensor field is preserved with no migration.
    # Append-per-distinct-reading: idempotent on (device_key, captured_at) so a
    # retry storm doesn't duplicate, where device_key = mac|device_id|source|room.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS device_reading_log (
            received_at  TEXT NOT NULL,   -- server receipt (UTC), always set
            captured_at  TEXT,            -- device timestamp (UTC) if sent, else NULL
            dedup_key    TEXT NOT NULL,   -- captured_at, or received_at when the
                                          -- device sent no/unparseable timestamp.
                                          -- NEVER NULL, so the PK actually dedups
                                          -- (SQLite treats NULLs in a PK as all
                                          -- distinct → a NULL captured_at would
                                          -- never collapse retries).
            device_key   TEXT NOT NULL,   -- mac|device_id|source|room, for dedup + grouping
            device_id    TEXT,
            mac          TEXT,
            room         TEXT,
            source       TEXT,
            temp_c       REAL,
            humidity_pct REAL,
            pressure_hpa REAL,
            payload_json TEXT NOT NULL,   -- the FULL raw reading, lossless
            PRIMARY KEY (device_key, dedup_key)
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_device_log_device ON device_reading_log(device_key, dedup_key)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_device_log_received ON device_reading_log(received_at)"
    )

    # V14: presence_periods — manually-flagged periods of household presence
    # (home / travel / guests) so future load-pattern analyses + LP calibration
    # can de-bias the rolling load profile by occupancy. Read by analytics
    # only at this stage — LP does not consume yet.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS presence_periods (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            start_utc   TEXT NOT NULL,
            end_utc     TEXT NOT NULL,
            kind        TEXT NOT NULL,    -- 'home' | 'travel' | 'guests'
            note        TEXT,
            created_at  TEXT NOT NULL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_presence_periods_range ON presence_periods(start_utc, end_utc)"
    )

    # V16: smart appliance scheduling. The `appliances` table is the catalogue
    # of managed devices (Samsung washer first, dishwasher/dryer later); the
    # `appliance_jobs` table records each "armed by remote-mode → fired or
    # cancelled" lifecycle. Trigger model: the LP solve queries SmartThings
    # remoteControlEnabled per enabled appliance; when true, an appliance_jobs
    # row is created/updated and an APScheduler one-shot DateTrigger cron is
    # registered at planned_start_utc.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS appliances (
            id                       INTEGER PRIMARY KEY AUTOINCREMENT,
            vendor                   TEXT NOT NULL,
            vendor_device_id         TEXT NOT NULL,
            name                     TEXT NOT NULL,
            device_type              TEXT NOT NULL,
            default_duration_minutes INTEGER NOT NULL DEFAULT 120,
            deadline_local_time      TEXT NOT NULL DEFAULT '07:00',
            typical_kw               REAL NOT NULL DEFAULT 0.5,
            enabled                  INTEGER NOT NULL DEFAULT 1,
            created_at               TEXT NOT NULL,
            UNIQUE(vendor, vendor_device_id)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS appliance_jobs (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            appliance_id        INTEGER NOT NULL,
            status              TEXT NOT NULL DEFAULT 'scheduled',
            armed_at_utc        TEXT NOT NULL,
            deadline_utc        TEXT NOT NULL,
            duration_minutes    INTEGER NOT NULL,
            planned_start_utc   TEXT NOT NULL,
            planned_end_utc     TEXT NOT NULL,
            avg_price_pence     REAL,
            actual_start_utc    TEXT,
            error_msg           TEXT,
            last_replan_at_utc  TEXT,
            created_at          TEXT NOT NULL,
            updated_at          TEXT NOT NULL,
            FOREIGN KEY (appliance_id) REFERENCES appliances(id)
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_appliance_jobs_status_planned "
        "ON appliance_jobs(status, planned_start_utc)"
    )
    # Partial unique index: one active session per appliance.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_appliance_jobs_one_active "
        "ON appliance_jobs(appliance_id) "
        "WHERE status IN ('scheduled', 'running')"
    )
    # PR #234: cycle-completion poll. Records when the post-fire poller
    # detected the unit transition out of `run`/`pause` (used to time the
    # finished-laundry notification + downstream metrics).
    cur = conn.execute("PRAGMA table_info(appliance_jobs)")
    aj_cols = {str(r[1]) for r in cur.fetchall()}
    if "completed_at_utc" not in aj_cols:
        conn.execute("ALTER TABLE appliance_jobs ADD COLUMN completed_at_utc TEXT")
    # PR #235: capture actual energy via SmartThings powerConsumptionReport.
    # energy_start_wh = lifetime Wh counter at cycle start; actual_kwh =
    # (counter_at_complete − counter_at_start) / 1000. Both NULL when the
    # device doesn't report the capability or the snapshot was missed.
    if "energy_start_wh" not in aj_cols:
        conn.execute("ALTER TABLE appliance_jobs ADD COLUMN energy_start_wh REAL")
    if "actual_kwh" not in aj_cols:
        conn.execute("ALTER TABLE appliance_jobs ADD COLUMN actual_kwh REAL")

    # Re-arm latch (2026-06-28). Some washer firmwares leave
    # ``remoteControlEnabled`` ON after a cycle finishes, so reconcile would
    # re-arm and re-run the SAME load on the next LP solve. This boolean
    # latches True when a cycle reaches a terminal state and is only cleared
    # once Smart Control is observed OFF — so a fresh manual arm (off→on) is
    # required before the appliance runs again. Persisted (not in-process) so
    # a restart can't bypass it.
    cur = conn.execute("PRAGMA table_info(appliances)")
    ap_cols = {str(r[1]) for r in cur.fetchall()}
    if "rearm_block_until_off" not in ap_cols:
        conn.execute(
            "ALTER TABLE appliances ADD COLUMN "
            "rearm_block_until_off INTEGER NOT NULL DEFAULT 0"
        )
    # #849: when the latch was set (UTC ISO) — drives the "blocked > 30 min"
    # notification and the API's rearm_blocked_since. NULL = not blocked / legacy.
    if "rearm_blocked_since" not in ap_cols:
        conn.execute("ALTER TABLE appliances ADD COLUMN rearm_blocked_since TEXT")
    # #849 review: HEM-observed arm-signal state (survives restarts).
    for _col in (
        "last_switch_value", "last_switch_ts", "switch_on_ts", "switch_on_observed_at",
        "last_remote_ts", "remote_cand_ts", "remote_cand_observed_at", "last_remote_mode",
    ):
        if _col not in ap_cols:
            conn.execute(f"ALTER TABLE appliances ADD COLUMN {_col} TEXT")
    # Legacy latched rows (pre-#849) have no since-stamp: backfill so the
    # blocked notification / evidence reference work for them too.
    conn.execute(
        "UPDATE appliances SET rearm_blocked_since = ? "
        "WHERE rearm_block_until_off = 1 AND rearm_blocked_since IS NULL",
        (datetime.now(UTC).isoformat(),),
    )

    # V11-A (#194): closed-loop replay needs cloud cover at solve-time.
    # Without this column, lp_replay._reconstruct_weather passes 0.0 to
    # HourlyForecast and skips cloud attenuation, so replay PV is marginally
    # higher than the original LP saw — an attribution-killing fidelity gap
    # for any PV-side regression test (cloud-aware calibration #232 included).
    cur = conn.execute("PRAGMA table_info(meteo_forecast_history)")
    mfh_cols = {str(r[1]) for r in cur.fetchall()}
    if "cloud_cover_pct" not in mfh_cols:
        conn.execute("ALTER TABLE meteo_forecast_history ADD COLUMN cloud_cover_pct REAL")

    # V11-A: nullable forensic / replay-aid fields on lp_inputs_snapshot.
    # ``dhw_draw_prior_json`` populated by V11-C (#196), ``occupancy_prior_json``
    # by V11-D (#197). Both stay NULL until those stories ship — this PR just
    # reserves the columns so V11-C/D don't need their own migration.
    cur = conn.execute("PRAGMA table_info(lp_inputs_snapshot)")
    lp_cols = {str(r[1]) for r in cur.fetchall()}
    if "forecast_fetch_at_utc" not in lp_cols:
        conn.execute("ALTER TABLE lp_inputs_snapshot ADD COLUMN forecast_fetch_at_utc TEXT")
    if "exogenous_snapshot_json" not in lp_cols:
        conn.execute("ALTER TABLE lp_inputs_snapshot ADD COLUMN exogenous_snapshot_json TEXT")
    if "dhw_draw_prior_json" not in lp_cols:
        conn.execute("ALTER TABLE lp_inputs_snapshot ADD COLUMN dhw_draw_prior_json TEXT")
    if "occupancy_prior_json" not in lp_cols:
        conn.execute("ALTER TABLE lp_inputs_snapshot ADD COLUMN occupancy_prior_json TEXT")
    # Infeasible-replay column. NULL on rows written before this migration
    # (interpret as 'Optimal' — only successful solves were snapshotted prior).
    # From 2026-05-19 onwards the Infeasible branch in _run_optimizer_lp also
    # writes a snapshot so the constraints can be replayed offline.
    if "lp_status" not in lp_cols:
        conn.execute("ALTER TABLE lp_inputs_snapshot ADD COLUMN lp_status TEXT")
    # #929: soc_initial_kwh / tank_initial_c are the values the LP was SEEDED with, which are
    # rolled forward to slot 0 when LP_INITIAL_*_ROLL_FORWARD_ENABLED. These two keep the
    # RAW measured reading so audits never mistake a rolled value for a measurement.
    if "soc_measured_kwh" not in lp_cols:
        conn.execute("ALTER TABLE lp_inputs_snapshot ADD COLUMN soc_measured_kwh REAL")
    if "tank_measured_c" not in lp_cols:
        conn.execute("ALTER TABLE lp_inputs_snapshot ADD COLUMN tank_measured_c REAL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_lp_inputs_snapshot_forecast_fetch ON lp_inputs_snapshot(forecast_fetch_at_utc)"
    )

    # Older DBs predate the dispatch_decisions audit columns. The CREATE TABLE
    # at SCHEMA-load time declares them for fresh installs, but a long-lived
    # prod DB needs explicit ALTER TABLE migrations. ``persist_dispatch_decisions``
    # writes None into these columns until the margin-guard slice ships, so the
    # migration is a pure compatibility fix — no behavior change.
    cur = conn.execute("PRAGMA table_info(dispatch_decisions)")
    dd_cols = {str(r[1]) for r in cur.fetchall()}
    if "export_price_p_kwh" not in dd_cols:
        conn.execute("ALTER TABLE dispatch_decisions ADD COLUMN export_price_p_kwh REAL")
    if "refill_price_p_kwh" not in dd_cols:
        conn.execute("ALTER TABLE dispatch_decisions ADD COLUMN refill_price_p_kwh REAL")
    if "economic_margin_p_kwh" not in dd_cols:
        conn.execute("ALTER TABLE dispatch_decisions ADD COLUMN economic_margin_p_kwh REAL")
    # #274: per-slot percentile of the Outgoing Agile rate within the LP
    # horizon — where in the day's Outgoing distribution did this export sit?
    if "outgoing_rate_percentile" not in dd_cols:
        conn.execute("ALTER TABLE dispatch_decisions ADD COLUMN outgoing_rate_percentile REAL")
    # Older DBs predate the cloud-aware PV table (PR #232). Idempotent — when
    # the table is already created at SCHEMA-load time this block is a no-op.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pv_calibration_hourly_cloud (
            hour_utc        INTEGER NOT NULL CHECK(hour_utc >= 0 AND hour_utc < 24),
            cloud_bucket    INTEGER NOT NULL CHECK(cloud_bucket >= 0 AND cloud_bucket < 4),
            factor          REAL NOT NULL,
            samples         INTEGER NOT NULL,
            window_days     INTEGER NOT NULL,
            computed_at     TEXT NOT NULL,
            PRIMARY KEY (hour_utc, cloud_bucket)
        )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS forecast_skill_log (
            date_utc TEXT NOT NULL,
            hour_of_day INTEGER NOT NULL CHECK(hour_of_day >= 0 AND hour_of_day < 24),
            predicted_temp_c REAL,
            actual_temp_c REAL,
            predicted_pv_kwh REAL,
            actual_pv_kwh REAL,
            predicted_load_kwh REAL,
            actual_load_kwh REAL,
            built_at_utc TEXT NOT NULL,
            PRIMARY KEY (date_utc, hour_of_day)
        )"""
    )
    cur = conn.execute("PRAGMA table_info(forecast_skill_log)")
    fsl_cols = {str(r[1]) for r in cur.fetchall()}
    if "predicted_load_kwh" not in fsl_cols:
        conn.execute("ALTER TABLE forecast_skill_log ADD COLUMN predicted_load_kwh REAL")
    if "actual_load_kwh" not in fsl_cols:
        conn.execute("ALTER TABLE forecast_skill_log ADD COLUMN actual_load_kwh REAL")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_forecast_skill_log_date ON forecast_skill_log(date_utc)"
    )
    # Per-slot PV forecast error log (issue #462). Persists, for each half-hour
    # slot, the COMMITTED PV-generation forecast (stitched across LP solves — the
    # forecast as known when the slot began) vs the realised actual, so model
    # improvement has a slot-level history and the /pv/today accuracy block has a
    # real baseline for already-elapsed slots. Distinct from forecast_skill_log
    # (which is hourly and sourced from raw meteo snapshots, not the committed LP
    # plan). One row per slot; rebuilt nightly, idempotent on slot_time_utc.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS pv_error_log (
            slot_time_utc   TEXT PRIMARY KEY,
            run_id          INTEGER,
            forecast_kwh    REAL,
            actual_kwh      REAL,
            error_kwh       REAL,
            built_at_utc    TEXT NOT NULL,
            ceiling_kwh     REAL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_pv_error_log_slot ON pv_error_log(slot_time_utc)"
    )

    # load_error_log — per-slot committed LOAD forecast vs realised total load
    # (the load analog of pv_error_log; Phase-1 measurement for load calibration).
    # ``forecast_kwh`` = committed total (base_load + dhw + space); ``forecast_base_kwh``
    # = the LP's exogenous residual-load input alone (what the load profile forecasts
    # and a future recent-bias corrector would target). ``actual_kwh`` = measured
    # total household load (pv_realtime_history.load_power_kw mean × 0.5 h). Per-slot
    # we can only measure TOTAL (no per-slot Daikin meter); the Daikin daily check
    # separates the heat-pump component. One row per slot; rebuilt nightly,
    # idempotent on slot_time_utc.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS load_error_log (
            slot_time_utc    TEXT PRIMARY KEY,
            forecast_kwh     REAL,
            forecast_base_kwh REAL,
            actual_kwh       REAL,
            error_kwh        REAL,
            built_at_utc     TEXT NOT NULL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_load_error_log_slot ON load_error_log(slot_time_utc)"
    )
    # dhw_error_log — committed LP DHW forecast vs realised Daikin DHW energy,
    # per LOCAL 2-hour bucket (the Daikin consumption API's native resolution;
    # honest granularity beats fabricated 30-min splits). PR C, 2026-07-02 LP
    # audit: DHW was the largest unmonitored forecast stream.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS dhw_error_log (
            day          TEXT NOT NULL,
            bucket_idx   INTEGER NOT NULL CHECK (bucket_idx BETWEEN 0 AND 11),
            forecast_kwh REAL,
            actual_kwh   REAL,
            error_kwh    REAL,
            built_at_utc TEXT NOT NULL,
            applied_factor REAL,
            mode         TEXT,
            PRIMARY KEY (day, bucket_idx)
        )"""
    )
    # dhw_bucket_bias open-loop learning needs the factor that was IN FORCE
    # when each row's forecast was committed (1.0/NULL while disabled) plus the
    # optimization mode, so the learner can de-bias (raw = forecast/factor) and
    # filter to normal-mode rows. NULL on pre-migration rows = factor 1.0,
    # mode unknown→treated as normal (prod has only ever logged normal days).
    del_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(dhw_error_log)")}
    if del_cols and "applied_factor" not in del_cols:
        conn.execute("ALTER TABLE dhw_error_log ADD COLUMN applied_factor REAL")
    if del_cols and "mode" not in del_cols:
        conn.execute("ALTER TABLE dhw_error_log ADD COLUMN mode TEXT")
    # Daily export opportunity cost: what the day's export earned on the current
    # flat SEG tariff vs what it WOULD have earned on Outgoing Agile. The running
    # tally of money left on the table by not being on Agile export — ammunition
    # to push Octopus to switch. One row per local day, recomputed idempotently.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS export_opportunity_log (
            day                TEXT PRIMARY KEY,
            export_kwh         REAL,
            seg_pence          REAL,
            agile_pence        REAL,
            opportunity_pence  REAL,
            computed_at_utc    TEXT NOT NULL
        )"""
    )
    # Older DBs predate the Daikin LWT calibration table — idempotent CREATE.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS daikin_lwt_kw_calibration (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            k_per_degc REAL NOT NULL,
            samples INTEGER NOT NULL,
            window_days INTEGER NOT NULL,
            rmse_kwh REAL,
            bias_kwh REAL,
            computed_at TEXT NOT NULL
        )"""
    )
    # W2 thermal learner (#540) — building τ / UA / C learned from indoor
    # sensor decay + the measured-indoor HDD regression. Single row, same
    # pattern as daikin_lwt_kw_calibration. τ and UA carry separate quality
    # fields so τ (any cool night) can land months before UA (needs winter).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS building_thermal_calibration (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            tau_hours REAL,
            tau_r2_median REAL,
            tau_episodes INTEGER,
            tau_window_days INTEGER,
            tau_computed_at TEXT,
            ua_w_per_k REAL,
            ua_r2 REAL,
            ua_samples INTEGER,
            ua_window_days INTEGER,
            ua_assumed_cop REAL,
            ua_source TEXT,
            ua_computed_at TEXT,
            c_kwh_per_k REAL,
            c_source TEXT,
            c_ua_basis_w_per_k REAL,
            computed_at TEXT NOT NULL
        )"""
    )
    # #841 — the UA that C = tau x UA was computed from (NULL = unknown basis).
    btc_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(building_thermal_calibration)")}
    if btc_cols and "c_ua_basis_w_per_k" not in btc_cols:
        conn.execute("ALTER TABLE building_thermal_calibration ADD COLUMN c_ua_basis_w_per_k REAL")
    # DHW LP-owned economic shadow (#714). One row per shadow solve: the committed
    # (pinned) grid cost vs the LP-owned grid cost on the SAME inputs, plus the comfort
    # deficit (°C below floor at any shower boundary). The enable gate reads this — the
    # LP-owned regime is only ever suggested after a run of days where it is BOTH cheaper
    # AND leaves comfort untouched.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS dhw_lp_shadow_log (
            run_at_utc TEXT PRIMARY KEY,
            day TEXT NOT NULL,
            cost_pinned_p REAL NOT NULL,
            cost_lp_owned_p REAL NOT NULL,
            delta_p REAL NOT NULL,
            comfort_deficit_c REAL NOT NULL,
            horizon_days REAL,
            terminal_credit_p REAL,
            e_dhw_fixed_kwh REAL,
            e_dhw_lp_kwh REAL,
            n_tank_rows INTEGER
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_dhw_shadow_day ON dhw_lp_shadow_log(day)"
    )
    # DHW tank calibration (#714 rewrite). ONE row per component so the UA fit and
    # the draw-event observability land independently. The rewrite's cardinal rule
    # — no energy counter, thermometer only — means there is no COP row here: the
    # COP is the certified databook curve, never a fit (#719).
    conn.execute(
        """CREATE TABLE IF NOT EXISTS dhw_calibration (
            component TEXT PRIMARY KEY,
            fitted_at_utc TEXT NOT NULL,
            status TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            n_samples INTEGER,
            r2 REAL,
            window_days INTEGER
        )"""
    )
    # #831 — one row per scored local day (daily Cosy scorecard). Indexed
    # columns for the table/trend; everything else lives in payload_json.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS cosy_scorecard_daily (
            date                TEXT PRIMARY KEY,
            score               TEXT,
            peak_import_kwh     REAL,
            import_kwh          REAL,
            import_cost_gbp     REAL,
            avg_import_p        REAL,
            ideal_avg_import_p  REAL,
            net_cost_gbp        REAL,
            payload_json        TEXT NOT NULL,
            built_at_utc        TEXT NOT NULL
        )"""
    )
    # #838 — per-slot LWT learning log: PLANNED fields upserted at every
    # dispatch, REALISED fields filled by the nightly lwt_learning_job.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS lwt_learning_log (
            slot_time_utc   TEXT PRIMARY KEY,
            run_id          INTEGER,
            written_at_utc  TEXT,
            plan_updated_at_utc TEXT,
            ceiling_c       REAL,
            gain_kw         REAL,
            pv_real_kw      REAL,
            source          TEXT,
            coast_mode      TEXT,
            offset_lp_raw   REAL,
            offset_written  REAL,
            indoor_pred_c   REAL,
            floor_c         REAL,
            margin_c        REAL,
            outdoor_fc_c    REAL,
            e_space_kwh     REAL,
            cop_space       REAL,
            price_band      TEXT,
            curve_lwt_c         REAL,
            coast_target_lwt_c  REAL,
            coast_delta_c       REAL,
            indoor_real_c   REAL,
            indoor_rooms_json TEXT,
            indoor_min_c    REAL,
            outdoor_real_c  REAL,
            lwt_actual_c    REAL,
            device_offset   REAL,
            heating_kwh     REAL,
            heating_kwh_source TEXT,
            filled_at_utc   TEXT
        )"""
    )
    lwt_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(lwt_learning_log)")}
    if lwt_cols and "plan_updated_at_utc" not in lwt_cols:
        conn.execute("ALTER TABLE lwt_learning_log ADD COLUMN plan_updated_at_utc TEXT")
    if lwt_cols and "ceiling_c" not in lwt_cols:
        conn.execute("ALTER TABLE lwt_learning_log ADD COLUMN ceiling_c REAL")
    if lwt_cols and "gain_kw" not in lwt_cols:
        conn.execute("ALTER TABLE lwt_learning_log ADD COLUMN gain_kw REAL")
    if lwt_cols and "pv_real_kw" not in lwt_cols:
        conn.execute("ALTER TABLE lwt_learning_log ADD COLUMN pv_real_kw REAL")
    if lwt_cols and "heating_kwh_source" not in lwt_cols:
        conn.execute("ALTER TABLE lwt_learning_log ADD COLUMN heating_kwh_source TEXT")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS lwt_learning_daily (
            date            TEXT PRIMARY KEY,
            n_coast_slots   INTEGER,
            n_heat_slots    INTEGER,
            ua_est_w_per_k  REAL,
            k_est_kw_per_c  REAL,
            pred_err_mean_c REAL,
            pred_err_p90_c  REAL,
            payload_json    TEXT NOT NULL,
            built_at_utc    TEXT NOT NULL
        )"""
    )
    # W2 observability (#540): the learner's LAST run summary — episodes/HDD-days
    # collected + skip reasons — so the UI can show "learning in progress, N/5
    # decay nights" even while the calibration itself is still on env defaults.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS thermal_learning_progress (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            updated_at TEXT NOT NULL,
            result_json TEXT NOT NULL
        )"""
    )
    # Read-only view that exposes daikin_telemetry.fetched_at as ISO 8601
    # alongside the raw float-epoch column. Productive code paths (estimator,
    # service.py rate calcs) consume the float directly for sub-second math —
    # changing the underlying column would force every consumer to parse
    # strings, ~100× slower with no behaviour gain. The view is for human
    # exploration / ad-hoc audit queries that expect ISO-shaped timestamps,
    # so they don't silently get 0 rows from `WHERE fetched_at LIKE '%'`.
    conn.execute("DROP VIEW IF EXISTS daikin_telemetry_iso")
    conn.execute(
        """CREATE VIEW daikin_telemetry_iso AS
           SELECT
               strftime('%Y-%m-%dT%H:%M:%fZ', fetched_at, 'unixepoch') AS fetched_at_iso,
               fetched_at AS fetched_at_epoch,
               source, tank_temp_c, indoor_temp_c, outdoor_temp_c,
               tank_target_c, lwt_actual_c, mode, weather_regulation,
               is_on, tank_on, holiday_active, tank_holiday_active
           FROM daikin_telemetry"""
    )


def init_db() -> None:
    """Create tables if missing and apply lightweight migrations."""
    with _lock:
        conn = get_connection()
        try:
            conn.executescript(SCHEMA)
            _migrate_schema(conn)
            conn.commit()
        finally:
            conn.close()


def _normalize_utc_iso(ts: str) -> str:
    """Normalize any ISO timestamp to canonical UTC Z format for consistent DB storage and string-sort.

    Parses the timestamp, converts to UTC, and returns 'YYYY-MM-DDTHH:MM:SSZ'.
    Raises ValueError if the string cannot be parsed.
    """
    s = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        logger.warning("TZ-AUDIT: naive timestamp received (assumed UTC): %s", ts)
        dt = dt.replace(tzinfo=UTC)
    elif dt.utcoffset().total_seconds() != 0:
        logger.warning("TZ-AUDIT: non-UTC offset in Octopus timestamp (converting): %s", ts)
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def save_agile_rates(rates: list[dict[str, Any]], tariff_code: str) -> int:
    """Upsert Agile rate rows. Each rate dict: value_inc_vat, valid_from, valid_to (ISO).

    Timestamps are normalized to UTC Z format before storage so that SQLite string-sort
    and period comparisons are always timezone-consistent.
    """
    if not rates or not tariff_code:
        return 0
    now = datetime.now(UTC).isoformat()
    tz_local = ZoneInfo(config.BULLETPROOF_TIMEZONE)
    n = 0
    first_ts: str | None = None
    last_ts: str | None = None
    with _lock:
        conn = get_connection()
        try:
            for r in rates:
                vf = r.get("valid_from")
                vt = r.get("valid_to")
                v = r.get("value_inc_vat")
                if vf is None or vt is None or v is None:
                    continue
                try:
                    vf_norm = _normalize_utc_iso(str(vf))
                    vt_norm = _normalize_utc_iso(str(vt))
                except ValueError:
                    logger.error("TZ-AUDIT: unparseable timestamp skipped: vf=%s vt=%s", vf, vt)
                    continue
                conn.execute(
                    """INSERT INTO agile_rates (valid_from, valid_to, value_inc_vat, tariff_code, fetched_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(valid_from, tariff_code) DO UPDATE SET
                         valid_to=excluded.valid_to,
                         value_inc_vat=excluded.value_inc_vat,
                         fetched_at=excluded.fetched_at""",
                    (vf_norm, vt_norm, float(v), tariff_code, now),
                )
                if first_ts is None:
                    first_ts = vf_norm
                last_ts = vt_norm
                n += 1
            conn.commit()
        finally:
            conn.close()
    if n and first_ts and last_ts:
        dt_first = datetime.fromisoformat(first_ts.replace("Z", "+00:00"))
        dt_last = datetime.fromisoformat(last_ts.replace("Z", "+00:00"))
        logger.info(
            "TZ-AUDIT: saved %d rates for %s | UTC %s → %s | local %s → %s",
            n,
            tariff_code,
            first_ts,
            last_ts,
            dt_first.astimezone(tz_local).strftime("%a %d %b %H:%M %Z"),
            dt_last.astimezone(tz_local).strftime("%a %d %b %H:%M %Z"),
        )
    return n


def save_agile_export_rates(rates: list[dict[str, Any]], tariff_code: str) -> int:
    """Upsert Agile **export** (Outgoing) rate rows into ``agile_export_rates``.

    Mirror of :func:`save_agile_rates`: each rate dict has ``value_inc_vat``,
    ``valid_from``, ``valid_to`` (ISO). Timestamps normalised to UTC Z.
    """
    if not rates or not tariff_code:
        return 0
    now = datetime.now(UTC).isoformat()
    n = 0
    with _lock:
        conn = get_connection()
        try:
            for r in rates:
                vf = r.get("valid_from")
                vt = r.get("valid_to")
                v = r.get("value_inc_vat")
                if vf is None or vt is None or v is None:
                    continue
                try:
                    vf_norm = _normalize_utc_iso(str(vf))
                    vt_norm = _normalize_utc_iso(str(vt))
                except ValueError:
                    logger.error("TZ-AUDIT: unparseable export timestamp skipped: vf=%s vt=%s", vf, vt)
                    continue
                conn.execute(
                    """INSERT INTO agile_export_rates (valid_from, valid_to, value_inc_vat, tariff_code, fetched_at)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(valid_from, tariff_code) DO UPDATE SET
                         valid_to=excluded.valid_to,
                         value_inc_vat=excluded.value_inc_vat,
                         fetched_at=excluded.fetched_at""",
                    (vf_norm, vt_norm, float(v), tariff_code, now),
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    if n:
        logger.info("Octopus export rates saved: %d rows for %s", n, tariff_code)
    return n


def get_agile_export_rates_in_range(
    period_from_iso: str,
    period_to_iso: str,
    tariff_code: str | None = None,
) -> list[dict[str, Any]]:
    """Return export rate rows whose ``valid_from`` falls in ``[period_from, period_to)``.

    Filtered to ``tariff_code`` (default: the configured
    ``OCTOPUS_EXPORT_TARIFF_CODE``; empty → no filter) so a second export
    product's rows can never price the current one (#810).
    Returns ``[]`` when the table is empty (no Outgoing tariff configured / not yet
    fetched). Caller is responsible for the fallback to a flat constant.
    """
    from .config import config as _config

    code = (tariff_code if tariff_code is not None else (_config.OCTOPUS_EXPORT_TARIFF_CODE or "")).strip()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT valid_from, valid_to, value_inc_vat, tariff_code
                   FROM agile_export_rates
                   WHERE valid_from >= ? AND valid_from < ?
                     AND (? = '' OR tariff_code = ?)
                   ORDER BY valid_from""",
                (period_from_iso, period_to_iso, code, code),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_agile_rate_at(ts_utc: datetime) -> float | None:
    """Import price (p/kWh, inc VAT) of the Agile slot covering *ts_utc*, or None.

    Used by the in-flight bridge's no-authority fallback (#693) to gate a
    blind ForceCharge/Backup bridge on the current slot being negative-priced.
    """
    from .config import config as _config

    tariff = (_config.OCTOPUS_TARIFF_CODE or "").strip()
    if not tariff:
        return None
    ts_z = ts_utc.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT value_inc_vat FROM agile_rates
                   WHERE tariff_code = ? AND valid_from <= ? AND valid_to > ?
                   ORDER BY valid_from DESC LIMIT 1""",
                (tariff, ts_z, ts_z),
            )
            r = cur.fetchone()
            return float(r["value_inc_vat"]) if r else None
        finally:
            conn.close()


def get_agile_rates_coverage_max(
    table: str = "agile_rates",
    tariff_code: str | None = None,
) -> str | None:
    """MAX(valid_from) in ``agile_rates`` or ``agile_export_rates`` (ISO Z string).

    Both tables normalise ``valid_from`` to UTC Z on save, so the strings are
    lexicographically comparable — the export-gap check (#691) relies on that.
    Pass ``tariff_code`` to scope coverage to the currently configured tariff:
    both tables are upsert-only, so rows from a previously configured code
    would otherwise mask a real gap after a tariff switch.
    Returns ``None`` when no matching rows exist.
    """
    if table not in ("agile_rates", "agile_export_rates"):
        raise ValueError(f"unsupported rates table: {table}")
    with _lock:
        conn = get_connection()
        try:
            if tariff_code:
                cur = conn.execute(
                    f"SELECT MAX(valid_from) AS mx FROM {table} WHERE tariff_code = ?",  # noqa: S608 — table validated above
                    (tariff_code,),
                )
            else:
                cur = conn.execute(f"SELECT MAX(valid_from) AS mx FROM {table}")  # noqa: S608 — table validated above
            r = cur.fetchone()
            return r["mx"] if r else None
        finally:
            conn.close()


def get_agile_rates_slots_for_local_day(
    tariff_code: str,
    local_date,  # datetime.date
    tz_name: str = "Europe/London",
) -> list[dict[str, Any]]:
    """All Agile slots that overlap the given local-day (handles DST).

    Returns 46 (spring-forward), 48 (normal), or 50 (fall-back) rows ordered
    by ``valid_from`` ASC. Each carries ``valid_from``, ``valid_to``,
    ``value_inc_vat``. Caller can colour-code by percentile etc.
    """
    from datetime import datetime as _dt
    from datetime import time as _time
    from datetime import timedelta as _td
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(tz_name)
    local_start = _dt.combine(local_date, _time(0, 0), tzinfo=tz)
    local_end = local_start + _td(days=1)
    utc_start = local_start.astimezone(UTC)
    utc_end = local_end.astimezone(UTC)
    return get_rates_for_period(tariff_code, utc_start, utc_end)


def get_rates_for_period(
    tariff_code: str,
    period_from_utc: datetime,
    period_to_utc: datetime,
) -> list[dict[str, Any]]:
    """Return rate rows ordered by valid_from."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT valid_from, valid_to, value_inc_vat, tariff_code, fetched_at
                   FROM agile_rates
                   WHERE tariff_code = ? AND valid_from < ? AND valid_to > ?
                   ORDER BY valid_from""",
                (
                    tariff_code,
                    period_to_utc.isoformat().replace("+00:00", "Z"),
                    period_from_utc.isoformat().replace("+00:00", "Z"),
                ),
            )
            rows = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()
    return rows


def upsert_action(
    *,
    plan_date: str,
    start_time: str,
    end_time: str,
    device: str,
    action_type: str,
    params: dict[str, Any] | None = None,
    status: str = "pending",
    restore_action_id: int | None = None,
) -> int:
    created = datetime.now(UTC).isoformat()
    params_json = json.dumps(params or {})
    with _lock:
        conn = get_connection()
        try:
            # Genuine upsert on the natural key (device, action_type, start_time).
            # Without this the function was a plain INSERT, so every re-plan that
            # re-emitted the same slot created a duplicate row — and because
            # clear_actions_in_range only removes *pending* rows in range, an
            # already-fired (completed) or in-flight row for the same slot was
            # never cleared, so the re-emit produced a past-dated pending dup
            # that fired again. Observed in prod: ~18 identical tank_warmup rows
            # in one day. Rule:
            #   * existing pending+future row  → refresh it (pick up new params)
            #   * existing completed/failed/in-flight row → SKIP (already handled;
            #     never recreate a past or actively-firing action)
            existing = conn.execute(
                """SELECT id, status, start_time, end_time FROM action_schedule
                   WHERE device = ? AND action_type = ? AND start_time = ?
                   ORDER BY id DESC""",
                (device, action_type, start_time),
            ).fetchall()
            if existing:
                now_iso = created
                refreshable = None
                for row in existing:
                    in_flight = (
                        row["status"] == "pending"
                        and row["start_time"] <= now_iso < (row["end_time"] or "")
                    )
                    if row["status"] == "pending" and not in_flight:
                        refreshable = row
                        break
                if refreshable is not None:
                    conn.execute(
                        """UPDATE action_schedule
                           SET date = ?, end_time = ?, params = ?, status = ?,
                               restore_action_id = ?, created_at = ?
                           WHERE id = ?""",
                        (
                            plan_date, end_time, params_json, status,
                            restore_action_id, created, refreshable["id"],
                        ),
                    )
                    conn.commit()
                    return int(refreshable["id"])
                # Only completed/failed/in-flight rows exist for this slot —
                # the action is already handled; do not create a duplicate.
                conn.commit()
                return int(existing[0]["id"])
            cur = conn.execute(
                """INSERT INTO action_schedule
                   (date, start_time, end_time, device, action_type, params, status,
                    restore_action_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    plan_date,
                    start_time,
                    end_time,
                    device,
                    action_type,
                    params_json,
                    status,
                    restore_action_id,
                    created,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def set_action_window(action_id: int, *, end_time: str, params: dict[str, Any]) -> None:
    """Re-bound an existing row without touching its status (#960: a setback row
    that already fired must still end where the morning warm-up starts)."""
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "UPDATE action_schedule SET end_time = ?, params = ? WHERE id = ?",
                (end_time, json.dumps(params or {}), action_id),
            )
            conn.commit()
        finally:
            conn.close()


def delete_pending_action(action_id: int) -> None:
    """Drop one still-pending row (never one that already fired)."""
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "DELETE FROM action_schedule WHERE id = ? AND status = 'pending'",
                (action_id,),
            )
            conn.commit()
        finally:
            conn.close()


def update_action_restore_link(action_id: int, restore_id: int) -> None:
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "UPDATE action_schedule SET restore_action_id = ? WHERE id = ?",
                (restore_id, action_id),
            )
            conn.commit()
        finally:
            conn.close()


def _row_action(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    if d.get("params"):
        try:
            d["params"] = json.loads(d["params"])
        except json.JSONDecodeError:
            d["params"] = {}
    return d


def mark_action(
    action_id: int,
    status: str,
    error_msg: str | None = None,
    executed_at: str | None = None,
) -> None:
    ex = executed_at or datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """UPDATE action_schedule SET status = ?, error_msg = ?, executed_at = ?
                   WHERE id = ?""",
                (status, error_msg, ex, action_id),
            )
            conn.commit()
        finally:
            conn.close()


def mark_action_user_overridden(
    action_id: int,
    overridden_at: str | None = None,
) -> None:
    """Phase 4.3: flag an action_schedule row as overridden by the user so the reconciler skips it."""
    ts = overridden_at or datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "UPDATE action_schedule SET overridden_by_user_at = ? WHERE id = ?",
                (ts, action_id),
            )
            conn.commit()
        finally:
            conn.close()


#: ``action_schedule.action_type`` of the row the "Banho extra hoje" control
#: writes (``src/dhw_boost.py``). It is born ``active`` + user-overridden so the
#: pre-fire reconciler treats it as the SOURCE of a user gesture; its lifecycle
#: (expiry / undo) is owned by ``state_machine.end_user_boost``.
USER_BOOST_ACTION_TYPE = "tank_user_boost"


def get_active_user_boost_rows() -> list[dict[str, Any]]:
    """Every boost row still ``active`` (any plan date, so a hold that crosses
    local midnight is still found), newest first."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM action_schedule WHERE device = 'daikin' "
                "AND action_type = ? AND status = 'active' ORDER BY start_time DESC, id DESC",
                (USER_BOOST_ACTION_TYPE,),
            )
            return [_row_action(r) for r in cur.fetchall()]
        finally:
            conn.close()


def finish_user_boost(action_id: int, *, end_time_iso: str, note: str) -> None:
    """Close a boost row: ``completed``, window cut to ``end_time_iso`` and the
    override flag CLEARED. Clearing matters: ``find_recent_user_override`` also
    matches on ``overridden_by_user_at`` alone for a few hours, and a finished
    boost must stop suppressing the plan the moment it ends."""
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "UPDATE action_schedule SET status = 'completed', end_time = ?, "
                "overridden_by_user_at = NULL, error_msg = ?, executed_at = ? WHERE id = ?",
                (end_time_iso, note, datetime.now(UTC).isoformat(), action_id),
            )
            conn.commit()
        finally:
            conn.close()


def insert_user_boost_row(
    *,
    plan_date: str,
    start_time: str,
    end_time: str,
    params: dict[str, Any],
    overridden_at: str,
) -> int:
    """ONE atomic INSERT of the boost row, already ``active`` and flagged
    overridden (no window in which the reconciler sees it half-built). The
    partial unique index ``idx_action_schedule_one_user_boost`` rejects a second
    live boost: raises ``sqlite3.IntegrityError``."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT INTO action_schedule
                   (date, start_time, end_time, device, action_type, params, status,
                    created_at, overridden_by_user_at)
                   VALUES (?, ?, ?, 'daikin', ?, ?, 'active', ?, ?)""",
                (plan_date, start_time, end_time, USER_BOOST_ACTION_TYPE,
                 json.dumps(params), overridden_at, overridden_at),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def expire_user_boost(action_id: int, *, end_time_iso: str, note: str) -> None:
    """The hold is over but the tank has NOT been handed back yet: CLEAR the
    override flag (the plan is no longer held) yet keep the row ``active`` so the
    heartbeat retries the restore. The window end and ``released_at`` are stamped
    on the FIRST release only (flag still set), so retries never move the
    give-up clock."""
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT params, overridden_by_user_at FROM action_schedule WHERE id = ? AND status = 'active'",
                (action_id,),
            ).fetchone()
            if row is None:
                return
            if row["overridden_by_user_at"]:  # first release
                try:
                    p = json.loads(row["params"] or "{}")
                except json.JSONDecodeError:
                    p = {}
                p["released_at"] = end_time_iso
                conn.execute(
                    "UPDATE action_schedule SET end_time = ?, params = ?, overridden_by_user_at = NULL, "
                    "error_msg = ? WHERE id = ?",
                    (end_time_iso, json.dumps(p), note, action_id),
                )
            else:
                conn.execute("UPDATE action_schedule SET error_msg = ? WHERE id = ?", (note, action_id))
            conn.commit()
        finally:
            conn.close()


def update_user_boost_meta(action_id: int, **fields: Any) -> None:
    """Merge bookkeeping keys (restore attempts, notified flag) into the boost
    row's params."""
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute("SELECT params FROM action_schedule WHERE id = ?", (action_id,)).fetchone()
            if row is None:
                return
            try:
                p = json.loads(row["params"] or "{}")
            except json.JSONDecodeError:
                p = {}
            p.update(fields)
            conn.execute("UPDATE action_schedule SET params = ? WHERE id = ?", (json.dumps(p), action_id))
            conn.commit()
        finally:
            conn.close()


def find_recent_user_override(
    device: str,
    *,
    within_hours: float,
    now_utc: datetime | None = None,
    exclude_action_types: tuple[str, ...] = (),
    respect_until_window_end: bool = False,
) -> dict[str, Any] | None:
    """Epic 14 (#386): the most-recent ``user_overridden`` action_schedule row
    for ``device`` whose override is still in effect. Returns ``None`` when no
    such row exists.

    An override qualifies when EITHER:
      * its ``overridden_by_user_at`` timestamp is inside the trailing
        ``within_hours`` window (the original fixed grace), OR
      * ``respect_until_window_end`` is set AND the overridden row's own
        planned window still covers now (``end_time > now``). This honours
        "if I change the tank/LWT by hand, don't touch it until the end of the
        planned window" for windows longer than ``within_hours`` (e.g. a
        multi-hour negative-price boost) — the 2026-06-07 requirement. The
        caller's live ``user_gesture_still_in_effect`` check remains the real
        safety gate: revert the manual change and HEM resumes control at once,
        so a far-future ``end_time`` can never wedge the schedule.

    Used by the heartbeat reconciler to propagate a user's manual gesture
    (e.g. tank power-off via Onecta) onto fresh rows the LP inserts after
    a replan, so the user doesn't have to keep undoing the same action.
    """
    now = now_utc or datetime.now(UTC)
    clauses: list[str] = ["device = ?", "overridden_by_user_at IS NOT NULL"]
    params: list[Any] = [device]
    if exclude_action_types:
        clauses.append("action_type NOT IN (" + ",".join("?" * len(exclude_action_types)) + ")")
        params.extend(exclude_action_types)
    time_terms: list[str] = []
    if within_hours > 0:
        # overridden_by_user_at is stored in +00:00 form (datetime.isoformat).
        time_terms.append("overridden_by_user_at >= ?")
        params.append((now - timedelta(hours=within_hours)).isoformat())
    if respect_until_window_end:
        # end_time is stored in Z form (dhw_policy._iso_z / lp_dispatch). Compare
        # against a Z-form "now" so the lexicographic boundary is exact — a
        # +00:00 "now" sorts after the same instant in Z form ('Z' > '+').
        time_terms.append("end_time > ?")
        params.append(now.isoformat().replace("+00:00", "Z"))
    if not time_terms:
        return None
    clauses.append("(" + " OR ".join(time_terms) + ")")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM action_schedule "
                "WHERE " + " AND ".join(clauses) + " "
                "ORDER BY overridden_by_user_at DESC LIMIT 1",
                tuple(params),
            )
            r = cur.fetchone()
            return _row_action(r) if r else None
        finally:
            conn.close()


def get_action_by_id(action_id: int) -> dict[str, Any] | None:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("SELECT * FROM action_schedule WHERE id = ?", (action_id,))
            r = cur.fetchone()
            return _row_action(r) if r else None
        finally:
            conn.close()


def get_actions_for_plan_date(plan_date: str, device: str | None = None) -> list[dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            if device:
                cur = conn.execute(
                    """SELECT * FROM action_schedule WHERE date = ? AND device = ?
                       ORDER BY start_time, id""",
                    (plan_date, device),
                )
            else:
                cur = conn.execute(
                    """SELECT * FROM action_schedule WHERE date = ?
                       ORDER BY device, start_time, id""",
                    (plan_date,),
                )
            return [_row_action(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_actions_for_plan_dates(plan_dates: list[str], device: str | None = None) -> list[dict[str, Any]]:
    """One query for several plan dates (heating-plan endpoint, #845)."""
    if not plan_dates:
        return []
    marks = ",".join("?" for _ in plan_dates)
    q = f"SELECT * FROM action_schedule WHERE date IN ({marks})"
    args: list[Any] = list(plan_dates)
    if device:
        q += " AND device = ?"
        args.append(device)
    q += " ORDER BY start_time, id"
    with _lock:
        conn = get_connection()
        try:
            return [_row_action(r) for r in conn.execute(q, args).fetchall()]
        finally:
            conn.close()


def mean_consumption_kwh_from_execution_logs(limit: int = 2000) -> float:
    """Rolling mean half-hourly kWh from execution_log (fallback 0.4)."""
    rows = get_execution_logs(limit=limit)
    kwhs = [float(r["consumption_kwh"] or 0) for r in rows if r.get("consumption_kwh") is not None]
    if not kwhs:
        return 0.4
    return sum(kwhs) / len(kwhs)


def get_half_hourly_agile_priors(
    tariff_code: str,
    *,
    window_days: int = 28,
    table: str = "agile_rates",
) -> dict[tuple[int, int], float]:
    """Median import (or export) price per UTC ``(hour, minute)`` half-hour bucket
    from the last *window_days* of Agile rates.

    Used by the LP horizon extender (S10.2 / #169) to fill D+1 slots when Octopus
    hasn't published tomorrow's prices yet (typically before ~16:00 BST). Buckets
    by (hour, minute) — 48 buckets — because Agile pricing varies meaningfully
    between :00 and :30 within the same hour (S10.8 / #175). Median per bucket
    is robust to outlier days (e.g. negative-price plunges) so a single weird
    Saturday doesn't skew the prior.

    Returns a dict mapping ``(hour_utc, minute) → pence/kWh`` where minute ∈ {0, 30}.
    Buckets absent from the window are absent from the dict; caller should fall back
    (e.g. mean of all buckets).
    """
    cutoff_iso = (datetime.now(UTC) - timedelta(days=window_days)).isoformat().replace("+00:00", "Z")
    by_bucket: dict[tuple[int, int], list[float]] = {}
    with _lock:
        conn = get_connection()
        try:
            # substr(valid_from, 12, 5) extracts "HH:MM" from "2026-04-27T14:30:00Z"
            cur = conn.execute(
                f"SELECT substr(valid_from, 12, 5) AS hhmm, value_inc_vat AS v "
                f"FROM {table} "
                f"WHERE tariff_code = ? AND valid_from > ?",
                (tariff_code, cutoff_iso),
            )
            for r in cur.fetchall():
                try:
                    hh, mm = r["hhmm"].split(":")
                    bucket = (int(hh), int(mm))
                    v = float(r["v"])
                except (TypeError, ValueError, KeyError, AttributeError):
                    continue
                by_bucket.setdefault(bucket, []).append(v)
        finally:
            conn.close()
    out: dict[tuple[int, int], float] = {}
    for bucket, vs in by_bucket.items():
        if vs:
            vs.sort()
            out[bucket] = vs[len(vs) // 2]
    return out


def half_hourly_residual_load_profile_kwh(
    *,
    window_days: int = 30,
) -> dict[tuple[int, int], float]:
    """Per-(hour, minute) MEDIAN *residual* (non-Daikin) load from real Fox
    telemetry. Subtracts physics-estimated Daikin draw per sample so the LP
    energy balance no longer double-counts Daikin.

    S10.13 (#179): the LP balance ``imp + pv + dis == base_load + exp + chg
    + (e_dhw + e_space)`` adds physics-predicted Daikin (``e_dhw + e_space``)
    on top of ``base_load`` from execution_log. After S10.9 switched
    base_load source to real Fox load_power_kw — which IS house total
    including Daikin's actual past draw — Daikin gets counted twice. This
    function applies the *same* physics estimator the LP uses for prediction
    (``predict_passive_daikin_load``) per past sample to back out the
    residual (non-Daikin) load.

    Outdoor temperature per sample comes from the canonical forecast snapshot
    store. When no historical match exists, fall through to the latest marked
    forecast snapshot for the same hour-of-year;
    if both miss, the sample is dropped rather than emitting a polluted
    residual. The previous behaviour used a 25 °C sentinel that pushed
    physics above the climate-curve cutoff and silently included un-subtracted
    Daikin in the residual — a phantom *inclusion*, not the "conservative
    no-subtraction" the comment claimed. Early-morning hours (sparse history
    coverage, biggest Daikin draw) suffered most.

    Empty `(hour, minute)` buckets fall back hour-of-day-aware: same hour's
    other half-bucket → median of `±2 h` neighbours → global median. Avoids
    the previous global-median fill that inherited mid-day load values for
    empty early-morning buckets.
    """
    from .config import config, cop_at_temperature
    from .physics import predict_passive_daikin_load

    cutoff_iso = (datetime.now(UTC) - timedelta(days=window_days)).isoformat().replace("+00:00", "Z")
    cop_curve = config.DAIKIN_COP_CURVE

    buckets: dict[tuple[int, int], list[float]] = {}
    samples_used = 0
    samples_dropped_no_meteo = 0
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT pv.captured_at, pv.load_power_kw,
                          (SELECT mv.temp_c
                           FROM meteo_forecast_value mv
                           JOIN meteo_forecast_snapshot ms
                             ON ms.forecast_fetch_at_utc = mv.forecast_fetch_at_utc
                           WHERE substr(mv.slot_time, 1, 13) = substr(pv.captured_at, 1, 13)
                             AND ms.forecast_fetch_at_utc < pv.captured_at
                           ORDER BY ms.forecast_fetch_at_utc DESC LIMIT 1) AS outdoor_history_c,
                          (SELECT mv.temp_c
                           FROM meteo_forecast_value mv
                           JOIN meteo_forecast_latest_state ls
                             ON ls.id = 1
                            AND ls.forecast_fetch_at_utc = mv.forecast_fetch_at_utc
                           WHERE substr(mv.slot_time, 1, 13) = substr(pv.captured_at, 1, 13)
                           LIMIT 1) AS outdoor_latest_c
                   FROM pv_realtime_history pv
                   WHERE pv.captured_at > ? AND pv.load_power_kw IS NOT NULL""",
                (cutoff_iso,),
            )
            rows = cur.fetchall()
        finally:
            conn.close()

    from datetime import datetime as _dt
    for row in rows:
        ts_str = row["captured_at"]
        load_kw = float(row["load_power_kw"])
        outdoor = row["outdoor_history_c"]
        if outdoor is None:
            outdoor = row["outdoor_latest_c"]
        if outdoor is None:
            samples_dropped_no_meteo += 1
            continue
        outdoor_c = float(outdoor)
        cop_at_t = cop_at_temperature(cop_curve, outdoor_c)
        e_space, e_dhw = predict_passive_daikin_load(
            [outdoor_c], [cop_at_t], [cop_at_t], slot_h=0.5
        )
        daikin_slot_kwh = e_space[0] + e_dhw[0]
        sample_slot_kwh = load_kw * 0.5
        residual = max(0.0, sample_slot_kwh - daikin_slot_kwh)
        try:
            ts = _dt.fromisoformat(str(ts_str).replace("Z", "+00:00"))
            local = ts.astimezone(ZoneInfo(config.BULLETPROOF_TIMEZONE))
        except (ValueError, TypeError):
            continue
        minute_bucket = 30 if local.minute >= 30 else 0
        buckets.setdefault((local.hour, minute_bucket), []).append(residual)
        samples_used += 1

    all_vals = [v for vs in buckets.values() for v in vs]
    if all_vals:
        all_vals.sort()
        global_fallback = all_vals[len(all_vals) // 2]
    else:
        global_fallback = mean_consumption_kwh_from_execution_logs(limit=2016)

    bucket_medians: dict[tuple[int, int], float] = {}
    for (h, m), vs in buckets.items():
        if vs:
            vs_sorted = sorted(vs)
            bucket_medians[(h, m)] = vs_sorted[len(vs_sorted) // 2]

    def _hour_aware_fallback(h: int, m: int) -> float:
        # Tier 1 — same hour, other half-bucket
        other = bucket_medians.get((h, 30 if m == 0 else 0))
        if other is not None:
            return other
        # Tier 2 — median of ±2 h band (any minute), excluding self
        neighbour_vals: list[float] = []
        for dh in (-2, -1, 1, 2):
            nh = (h + dh) % 24
            for nm in (0, 30):
                v = bucket_medians.get((nh, nm))
                if v is not None:
                    neighbour_vals.append(v)
        if neighbour_vals:
            neighbour_vals.sort()
            return neighbour_vals[len(neighbour_vals) // 2]
        # Tier 3 — global fallback (sparse-data degradation path)
        return global_fallback

    profile: dict[tuple[int, int], float] = {}
    empty_buckets = 0
    for h in range(24):
        for m in (0, 30):
            v = bucket_medians.get((h, m))
            if v is None:
                profile[(h, m)] = _hour_aware_fallback(h, m)
                empty_buckets += 1
            else:
                profile[(h, m)] = v

    logger.info(
        "residual_profile: %d samples used, %d dropped (no meteo match), "
        "%d/48 buckets empty (hour-aware fallback applied)",
        samples_used,
        samples_dropped_no_meteo,
        empty_buckets,
    )
    return profile


def tariff_aware_residual_load_profile_kwh(
    *,
    window_days: int = 30,
    min_samples_per_kind: int = 5,
) -> dict[tuple, float]:
    """Per-(hour, minute, slot_kind) MEDIAN residual load — captures the
    household's tariff-driven behavioural shift (e.g. cooking pulled into
    cheap windows; heating deferred during peak).

    Phase B2 (#306 follow-up): the legacy
    :func:`half_hourly_residual_load_profile_kwh` returned one median per
    half-hour bucket regardless of price tier. After ~14 days on Agile, the
    family changed routines (lunch ~12:00 in cheap quartile, evening peak
    avoidance) but the LP forecast was treating "13:00 cheap day" the same
    as "13:00 peak day". This function adds the slot_kind dimension by
    joining with ``execution_log.slot_kind`` retrospectively.

    Returns a dict whose keys may be 2-tuples ``(hour, minute)`` or 3-tuples
    ``(hour, minute, kind)``. Caller looks up the most specific bucket
    available, falling back to the plain bucket. ``kind`` ∈ {``negative``,
    ``cheap``, ``standard``, ``peak``}.

    Buckets with fewer than ``min_samples_per_kind`` samples are dropped
    (graceful degradation): the caller's fallback to ``(hour, minute)``
    median still applies.
    """
    from .config import config, cop_at_temperature
    from .physics import predict_passive_daikin_load

    cutoff_iso = (datetime.now(UTC) - timedelta(days=window_days)).isoformat().replace("+00:00", "Z")
    cop_curve = config.DAIKIN_COP_CURVE

    # Step 1: build slot_kind lookup by half-hour bucket from execution_log.
    # Key shape: (YYYY-MM-DD, hour, 0|30) → kind.
    kind_by_slot: dict[tuple[str, int, int], str] = {}
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT timestamp, slot_kind FROM execution_log
                   WHERE timestamp > ? AND slot_kind IS NOT NULL""",
                (cutoff_iso,),
            )
            for row in cur.fetchall():
                ts_str = str(row["timestamp"])
                k = str(row["slot_kind"]).strip().lower()
                if not k:
                    continue
                try:
                    from datetime import datetime as _dt
                    ts = _dt.fromisoformat(ts_str.replace("Z", "+00:00"))
                    local = ts.astimezone(ZoneInfo(config.BULLETPROOF_TIMEZONE))
                except (ValueError, TypeError):
                    continue
                slot_key = (
                    local.date().isoformat(),
                    local.hour,
                    30 if local.minute >= 30 else 0,
                )
                # First-seen wins (heartbeat may write multiple rows per slot
                # before #308 dedup; slot_kind is consistent across them).
                kind_by_slot.setdefault(slot_key, k)
        finally:
            conn.close()

    # Step 2: walk pv_realtime samples, compute residual, key by both
    # (hour, minute) and (hour, minute, kind) when known.
    samples_used = 0
    samples_dropped_no_meteo = 0
    by_hm: dict[tuple[int, int], list[float]] = {}
    by_hmk: dict[tuple[int, int, str], list[float]] = {}
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT pv.captured_at, pv.load_power_kw,
                          (SELECT mv.temp_c
                           FROM meteo_forecast_value mv
                           JOIN meteo_forecast_snapshot ms
                             ON ms.forecast_fetch_at_utc = mv.forecast_fetch_at_utc
                           WHERE substr(mv.slot_time, 1, 13) = substr(pv.captured_at, 1, 13)
                             AND ms.forecast_fetch_at_utc < pv.captured_at
                           ORDER BY ms.forecast_fetch_at_utc DESC LIMIT 1) AS outdoor_history_c,
                          (SELECT mv.temp_c
                           FROM meteo_forecast_value mv
                           JOIN meteo_forecast_latest_state ls
                             ON ls.id = 1
                            AND ls.forecast_fetch_at_utc = mv.forecast_fetch_at_utc
                           WHERE substr(mv.slot_time, 1, 13) = substr(pv.captured_at, 1, 13)
                           LIMIT 1) AS outdoor_latest_c
                   FROM pv_realtime_history pv
                   WHERE pv.captured_at > ? AND pv.load_power_kw IS NOT NULL""",
                (cutoff_iso,),
            )
            rows = cur.fetchall()
        finally:
            conn.close()

    from datetime import datetime as _dt
    for row in rows:
        ts_str = row["captured_at"]
        load_kw = float(row["load_power_kw"])
        outdoor = row["outdoor_history_c"]
        if outdoor is None:
            outdoor = row["outdoor_latest_c"]
        if outdoor is None:
            samples_dropped_no_meteo += 1
            continue
        outdoor_c = float(outdoor)
        cop_at_t = cop_at_temperature(cop_curve, outdoor_c)
        e_space, e_dhw = predict_passive_daikin_load(
            [outdoor_c], [cop_at_t], [cop_at_t], slot_h=0.5
        )
        daikin_slot_kwh = e_space[0] + e_dhw[0]
        sample_slot_kwh = load_kw * 0.5
        residual = max(0.0, sample_slot_kwh - daikin_slot_kwh)
        try:
            ts = _dt.fromisoformat(str(ts_str).replace("Z", "+00:00"))
            local = ts.astimezone(ZoneInfo(config.BULLETPROOF_TIMEZONE))
        except (ValueError, TypeError):
            continue
        minute_bucket = 30 if local.minute >= 30 else 0
        hm = (local.hour, minute_bucket)
        by_hm.setdefault(hm, []).append(residual)
        slot_key = (local.date().isoformat(), local.hour, minute_bucket)
        kind = kind_by_slot.get(slot_key)
        if kind:
            by_hmk.setdefault((local.hour, minute_bucket, kind), []).append(residual)
        samples_used += 1

    # Step 3: build profile.
    profile: dict[tuple, float] = {}
    for hm, vs in by_hm.items():
        if vs:
            vs_sorted = sorted(vs)
            profile[hm] = vs_sorted[len(vs_sorted) // 2]
    for hmk, vs in by_hmk.items():
        if len(vs) >= min_samples_per_kind:
            vs_sorted = sorted(vs)
            profile[hmk] = vs_sorted[len(vs_sorted) // 2]

    n_kind_buckets = sum(1 for k in profile if len(k) == 3)
    logger.info(
        "tariff_aware_residual_profile: %d samples (%d dropped no-meteo); "
        "%d (h,m) buckets, %d (h,m,kind) buckets ≥%d samples each",
        samples_used, samples_dropped_no_meteo,
        sum(1 for k in profile if len(k) == 2),
        n_kind_buckets,
        min_samples_per_kind,
    )
    return profile


def _physics_daikin_slot_kwh(outdoor_c: float, cop_curve) -> float:
    """Pure-physics Daikin estimate (space + DHW) for one 0.5 h slot — the same
    estimator the LP uses for prediction. Shared by the residual builders."""
    from .config import cop_at_temperature
    from .physics import predict_passive_daikin_load
    cop_at_t = cop_at_temperature(cop_curve, outdoor_c)
    e_space, e_dhw = predict_passive_daikin_load(
        [outdoor_c], [cop_at_t], [cop_at_t], slot_h=0.5
    )
    return float(e_space[0] + e_dhw[0])


_RESIDUAL_V2_CACHE: dict[Any, tuple[float, dict[str, Any]]] = {}
_RESIDUAL_V2_TTL_S = 240.0  # 4 min — covers the multiple calls within one solve


def clear_residual_profile_cache() -> None:
    """Drop the residual_load_profile_v2 TTL cache (tests / forced refresh)."""
    _RESIDUAL_V2_CACHE.clear()


_RESIDUAL_V2_REFRESHING: set[Any] = set()
_RESIDUAL_V2_REFRESH_LOCK = threading.Lock()


def _kick_residual_refresh(cache_key: Any, kwargs: dict[str, Any]) -> None:
    """Start ONE background rebuild of ``cache_key`` (no-op if one is running)."""
    with _RESIDUAL_V2_REFRESH_LOCK:
        if cache_key in _RESIDUAL_V2_REFRESHING:
            return
        _RESIDUAL_V2_REFRESHING.add(cache_key)

    def _run() -> None:
        try:
            residual_load_profile_v2(**kwargs)  # fresh path re-populates the cache
        except Exception:
            logger.warning("residual_load_profile_v2 background refresh failed", exc_info=True)
        finally:
            with _RESIDUAL_V2_REFRESH_LOCK:
                _RESIDUAL_V2_REFRESHING.discard(cache_key)

    threading.Thread(target=_run, name="residual-v2-refresh", daemon=True).start()


def residual_load_profile_v2(
    *,
    window_days: int | None = None,
    end_date: str | None = None,
    min_samples_per_bucket: int = 4,
    use_cache: bool = True,
    allow_stale: bool = False,
) -> dict[str, Any]:
    """Day-of-week-aware residual (non-Daikin) household load profile with
    robust stats and a measured-split-calibrated Daikin subtraction (#477).

    Improves on :func:`half_hourly_residual_load_profile_kwh` in three ways:

    1. **Day-of-week buckets.** Each retained sample is bucketed into three
       tiers — ``(dow, h, m)``, ``(group, h, m)`` (group ∈ {"weekday",
       "weekend"}), and ``(h, m)``. The lookup (:func:`lookup_residual_kwh`)
       prefers the most specific tier with data, so weekday vs weekend routines
       are captured where there's enough history and gracefully fall back where
       there isn't.
    2. **Measured-split calibration.** The per-sample physics Daikin estimate is
       scaled so its per-day (or per-2h-bucket) sum matches the MEASURED
       Onecta/telemetry heating+DHW split (``daikin_consumption_2hourly`` →
       ``daikin_consumption_daily`` → pure physics fallback). Removes the
       systematic physics bias from the residual.
    3. **Robust stats + away-day exclusion.** Median per bucket (the central
       estimate the LP uses) plus the p75 spread (for the scenario LP). Days
       whose 09:00–21:00 residual signature is anomalously low ("away") are
       detected and excluded so the profile reflects the typical AT-HOME day.

    Returns one object consumed by every caller + the inspection endpoint::

        {"profile": {(dow,h,m)|(group,h,m)|(h,m): median_kwh},
         "spread":  {same keys: p75_kwh},
         "spread_p90": {same keys: p90_kwh (buckets with >= 8 samples; else p75)},
         "flat": float, "away_days": [iso...],
         "day_counts": {"weekday":N, "weekend":M, "away_excluded":K, "total":T},
         "calibrated_days": int, "physics_only_days": int}
    """
    from statistics import median as _median, quantiles as _quantiles

    from .config import config

    if window_days is None:
        window_days = int(getattr(config, "LP_LOAD_PROFILE_WINDOW_DAYS", 120) or 120)
    # Kill-switch: when off, behave ≈ legacy (only the (h,m) median tier, pure
    # physics, no away exclusion) so the LP plan can be rolled back live (#477).
    _v2 = bool(getattr(config, "LP_RESIDUAL_PROFILE_V2", True))
    away_fraction = float(getattr(config, "LP_AWAY_DAY_FRACTION", 0.4) or 0.0) if _v2 else 0.0
    # #922 — v3 builder (per-slot HP subtraction from measured Onecta energy,
    # mean/median statistic, weekday shrinkage, hard away exclusion). Kill switch
    # off → the v2 code path below, untouched.
    _v3 = _v2 and bool(getattr(config, "LP_RESIDUAL_PROFILE_V3", False))
    _v3_stat = str(getattr(config, "LP_RESIDUAL_STATISTIC", "mean") or "mean").strip().lower()
    if _v3_stat not in ("mean", "median"):
        _v3_stat = "mean"
    _v3_shrink = min(1.0, max(0.0, float(getattr(config, "LP_RESIDUAL_DOW_SHRINK", 0.5))))
    _v3_hard_away = bool(getattr(config, "LP_RESIDUAL_AWAY_HARD_EXCLUDE", True))
    _v3_key = (_v3_stat, round(_v3_shrink, 4), _v3_hard_away) if _v3 else None
    # During negative-price windows the system DELIBERATELY boosts consumption
    # (battery charge, appliance dispatch, tank to 65 °C). Those slots aren't the
    # household's organic at-home pattern — including them biases the load profile
    # (and thus the LP base-load forecast) upward for whichever (dow,hour) the
    # plunge happened to land on. Drop them from the sample. Kill-switch via
    # LP_LOAD_EXCLUDE_NEGATIVE_SLOTS=false.
    exclude_neg = bool(getattr(config, "LP_LOAD_EXCLUDE_NEGATIVE_SLOTS", True))
    # Drop HEM-commanded LWT-offset windows (+ thermal-lag tail) too — a positive
    # offset wakes the compressor (June phantom-heat self-loop), so that heat is
    # HEM-induced, not organic load. Same treatment as the negative-price boost.
    exclude_lwt = bool(getattr(config, "LP_LOAD_EXCLUDE_LWT_OFFSET_SLOTS", True))

    # Short-TTL cache — this 120-day rebuild runs the physics estimator over
    # ~thousands of pv samples and is called multiple times per optimizer solve
    # (optimizer + appliance_dispatch + the inputs view). The profile only moves
    # as new telemetry / the nightly Daikin sync land, so a 4-min TTL is safe and
    # collapses the per-solve cost to one rebuild. Keyed by DB_PATH so isolated
    # test DBs never share an entry.
    cache_key = (config.DB_PATH, window_days, end_date, min_samples_per_bucket, _v2, exclude_neg, exclude_lwt, _v3_key)
    if use_cache:
        ent = _RESIDUAL_V2_CACHE.get(cache_key)
        if ent is not None and ent[0] > time.monotonic():
            return ent[1]
        if allow_stale and ent is not None:
            # Stale-while-revalidate for read-only views: serve the expired
            # profile now and rebuild in the background (single-flight per key).
            _kick_residual_refresh(
                cache_key,
                dict(
                    window_days=window_days,
                    end_date=end_date,
                    min_samples_per_bucket=min_samples_per_bucket,
                    use_cache=True,
                ),
            )
            return ent[1]

    def _finish(res: dict[str, Any]) -> dict[str, Any]:
        if use_cache:
            _RESIDUAL_V2_CACHE[cache_key] = (time.monotonic() + _RESIDUAL_V2_TTL_S, res)
        return res

    cop_curve = config.DAIKIN_COP_CURVE
    tz = ZoneInfo(config.BULLETPROOF_TIMEZONE)
    # The window ENDS at end_date (local, inclusive) when given — so the Insights
    # navigator can scope the heatmap to a past period — else at now. The lower
    # bound is end − window_days. end_iso is None for the live (now) case so the
    # query keeps its original single-bound form.
    end_iso: str | None = None
    if end_date:
        try:
            end_local = datetime.fromisoformat(str(end_date)).replace(tzinfo=tz)
            anchor = (end_local + timedelta(days=1)).astimezone(UTC)  # exclusive upper bound
            end_iso = anchor.isoformat().replace("+00:00", "Z")
        except (ValueError, TypeError):
            end_iso = None
    anchor_utc = (
        datetime.fromisoformat(end_iso.replace("Z", "+00:00")) if end_iso else datetime.now(UTC)
    )
    cutoff_iso = (anchor_utc - timedelta(days=window_days)).isoformat().replace("+00:00", "Z")

    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT pv.captured_at, pv.load_power_kw,
                          (SELECT mv.temp_c
                           FROM meteo_forecast_value mv
                           JOIN meteo_forecast_snapshot ms
                             ON ms.forecast_fetch_at_utc = mv.forecast_fetch_at_utc
                           WHERE substr(mv.slot_time, 1, 13) = substr(pv.captured_at, 1, 13)
                             AND ms.forecast_fetch_at_utc < pv.captured_at
                           ORDER BY ms.forecast_fetch_at_utc DESC LIMIT 1) AS outdoor_history_c,
                          (SELECT mv.temp_c
                           FROM meteo_forecast_value mv
                           JOIN meteo_forecast_latest_state ls
                             ON ls.id = 1
                            AND ls.forecast_fetch_at_utc = mv.forecast_fetch_at_utc
                           WHERE substr(mv.slot_time, 1, 13) = substr(pv.captured_at, 1, 13)
                           LIMIT 1) AS outdoor_latest_c
                   FROM pv_realtime_history pv
                   WHERE pv.captured_at > ? AND pv.load_power_kw IS NOT NULL"""
                + (" AND pv.captured_at < ?" if end_iso else ""),
                (cutoff_iso, end_iso) if end_iso else (cutoff_iso,),
            )
            rows = cur.fetchall()
            # #818 — outdoor-temperature FALLBACK from the Daikin unit's own
            # sensor (execution_log.daikin_outdoor_temp, ~half-hourly since
            # 2026-01). meteo_forecast_value is pruned at 30 days, so without
            # this every sample older than the meteo retention was DROPPED and a
            # 120-day window learned from ~31 days (prod 2026-10-07: 23 wd / 8 we
            # days). Keyed by UTC hour string, mean over the hour.
            daikin_outdoor_by_hour: dict[str, float] = {}
            try:
                dcur = conn.execute(
                    """SELECT substr(timestamp, 1, 13) AS hk, AVG(daikin_outdoor_temp) AS t
                       FROM execution_log
                       WHERE timestamp > ? AND daikin_outdoor_temp IS NOT NULL"""
                    + (" AND timestamp < ?" if end_iso else "")
                    + " GROUP BY hk",
                    (cutoff_iso, end_iso) if end_iso else (cutoff_iso,),
                )
                for dr in dcur.fetchall():
                    if dr["t"] is not None:
                        daikin_outdoor_by_hour[str(dr["hk"])] = float(dr["t"])
            except Exception:  # noqa: BLE001 — fallback source must never break the profile
                daikin_outdoor_by_hour = {}
            # Negative-price slots over the window (same source the LP priced
            # against: execution_log.agile_price_pence), keyed by half-hour UTC
            # slot start so Pass 1 can drop the deliberately-boosted samples.
            neg_slots: set[str] = set()
            if exclude_neg:
                ncur = conn.execute(
                    """SELECT DISTINCT timestamp FROM execution_log
                       WHERE timestamp > ? AND agile_price_pence < 0"""
                    + (" AND timestamp < ?" if end_iso else ""),
                    (cutoff_iso, end_iso) if end_iso else (cutoff_iso,),
                )
                for nr in ncur.fetchall():
                    try:
                        nt = datetime.fromisoformat(str(nr["timestamp"]).replace("Z", "+00:00"))
                    except (ValueError, TypeError):
                        continue
                    nsm = (nt.minute // 30) * 30
                    neg_slots.add(
                        nt.replace(minute=nsm, second=0, microsecond=0)
                        .astimezone(UTC).isoformat().replace("+00:00", "Z")
                    )
        finally:
            conn.close()

    # HEM LWT-offset windows over the same span (Tracked by #540). Built OUTSIDE
    # the lock above — get_nonzero_lwt_offset_windows takes _lock itself. Expand
    # each window [start, end + thermal-lag tail) into half-hour UTC slot keys so
    # Pass 1 can drop the HEM-induced (phantom) heating the same way it drops the
    # negative-price boost. The tail mirrors the demand-gate decontamination.
    lwt_offset_slots: set[str] = set()
    if exclude_lwt:
        tail_h = 2 * max(0, int(getattr(config, "DAIKIN_LWT_PREHEAT_DECONTAM_TAIL_BUCKETS", 1)))
        for s_iso, e_iso in get_nonzero_lwt_offset_windows(cutoff_iso[:10], anchor_utc.date().isoformat()):
            try:
                s_w = datetime.fromisoformat(s_iso.replace("Z", "+00:00")).astimezone(UTC)
                e_w = (datetime.fromisoformat(e_iso.replace("Z", "+00:00")).astimezone(UTC)
                       + timedelta(hours=tail_h))
            except (ValueError, TypeError):
                continue
            cur_t = s_w.replace(minute=(s_w.minute // 30) * 30, second=0, microsecond=0)
            while cur_t < e_w:
                lwt_offset_slots.add(cur_t.isoformat().replace("+00:00", "Z"))
                cur_t += timedelta(minutes=30)

    # Pass 1 — parse, compute the pure-physics Daikin estimate per sample, and
    # accumulate physics totals per (local_date, 2h-bucket) for calibration.
    from datetime import datetime as _dt
    samples: list[tuple[datetime, str, int, float, float]] = []  # (local, date_iso, bucket_idx, load_slot_kwh, physics_slot_kwh)
    v3_samples: list[tuple[datetime, float, float, bool]] = []  # (utc ts, load_slot_kwh, physics_slot_kwh, excluded) — v3 only
    physics_bucket: dict[tuple[str, int], float] = {}
    physics_day: dict[str, float] = {}
    dropped_no_meteo = 0
    dropped_negative = 0
    dropped_lwt_offset = 0
    outdoor_from_daikin = 0
    for row in rows:
        outdoor = row["outdoor_history_c"]
        if outdoor is None:
            outdoor = row["outdoor_latest_c"]
        if outdoor is None:
            # Beyond the meteo retention → the Daikin's outdoor sensor (#818).
            outdoor = daikin_outdoor_by_hour.get(str(row["captured_at"])[:13])
            if outdoor is not None:
                outdoor_from_daikin += 1
        if outdoor is None:
            dropped_no_meteo += 1
            continue
        try:
            ts = _dt.fromisoformat(str(row["captured_at"]).replace("Z", "+00:00"))
            local = ts.astimezone(tz)
        except (ValueError, TypeError):
            continue
        _excluded = False
        if (exclude_neg and neg_slots) or lwt_offset_slots:
            sm = (ts.minute // 30) * 30
            skey = (ts.replace(minute=sm, second=0, microsecond=0)
                    .astimezone(UTC).isoformat().replace("+00:00", "Z"))
            if exclude_neg and skey in neg_slots:
                dropped_negative += 1
                _excluded = True
            elif skey in lwt_offset_slots:
                dropped_lwt_offset += 1
                _excluded = True
        # v3 keeps excluded slots in the per-slot load (the HP split of a 2h
        # bucket needs all 4 slots) and drops them from the tiers later.
        if _excluded and not _v3:
            continue
        load_slot = float(row["load_power_kw"]) * 0.5
        physics_slot = _physics_daikin_slot_kwh(float(outdoor), cop_curve)
        if _v3:
            v3_samples.append((ts.astimezone(UTC), load_slot, physics_slot, _excluded))
            continue
        date_iso = local.date().isoformat()
        b = local.hour // 2
        samples.append((local, date_iso, b, load_slot, physics_slot))
        physics_bucket[(date_iso, b)] = physics_bucket.get((date_iso, b), 0.0) + physics_slot
        physics_day[date_iso] = physics_day.get(date_iso, 0.0) + physics_slot

    if _v3 and v3_samples:
        return _finish(_residual_profile_v3_build(
            v3_samples, tz=tz, window_days=window_days, min_samples=min_samples_per_bucket,
            statistic=_v3_stat, dow_shrink=_v3_shrink, hard_away=_v3_hard_away,
            away_fraction=away_fraction, cutoff_iso=cutoff_iso, anchor_utc=anchor_utc,
            outdoor_from_daikin=outdoor_from_daikin, dropped_no_meteo=dropped_no_meteo,
            dropped_negative=dropped_negative, dropped_lwt_offset=dropped_lwt_offset,
        ))

    if not samples:
        flat = mean_fox_load_kwh_per_slot(limit=60)
        if flat is None:
            flat = mean_consumption_kwh_from_execution_logs(limit=2016)
        return _finish({
            "profile": {(h, m): flat for h in range(24) for m in (0, 30)},
            "hp_profile": {}, "hp_dhw_profile": {}, "hp_space_profile": {},
            "spread": {}, "spread_p90": {}, "flat": flat, "away_days": [],
            "outdoor_from_daikin_samples": outdoor_from_daikin,
            "no_outdoor_dropped_samples": dropped_no_meteo,
            "day_counts": {"weekday": 0, "weekend": 0, "away_excluded": 0,
                           "negative_excluded": dropped_negative,
                           "lwt_offset_excluded": dropped_lwt_offset, "total": 0},
            "calibrated_days": 0, "physics_only_days": 0,
        })

    # Measured Daikin split over the covered date range (helpers take _lock —
    # call them OUTSIDE our own lock block above).
    dates = sorted({s[1] for s in samples})
    measured_2h: dict[tuple[str, int], float] = {}
    # DHW fraction of the measured heat-pump energy per (date, 2h-bucket) and per
    # day, so the calibrated combined ``hp`` can be split into TANK (DHW) vs
    # HEATING (space) for the Insights heatmap. The physics estimator models only
    # space heating, so the split MUST come from the measured Onecta meters here,
    # not from the physics shape (#574 item 2).
    dhw_frac_2h: dict[tuple[str, int], float] = {}
    for r in get_daikin_consumption_2hourly_range(dates[0], dates[-1]):
        h_ = float(r.get("kwh_heating") or 0.0)
        d_ = float(r.get("kwh_dhw") or 0.0)
        tot = h_ + d_
        measured_2h[(str(r["date"]), int(r["bucket_idx"]))] = tot
        if tot > 1e-6:
            dhw_frac_2h[(str(r["date"]), int(r["bucket_idx"]))] = d_ / tot
    measured_day: dict[str, float] = {}
    dhw_frac_day: dict[str, float] = {}
    for r in get_daikin_consumption_daily_range(dates[0], dates[-1]):
        h_ = float(r.get("kwh_heating") or 0.0)
        d_ = float(r.get("kwh_dhw") or 0.0)
        tot = h_ + d_
        measured_day[str(r["date"])] = tot
        if tot > 1e-6:
            dhw_frac_day[str(r["date"])] = d_ / tot

    def _clamp_k(k: float) -> float:
        return min(5.0, max(0.2, k))

    # Calibration factor per (date, bucket): prefer 2-hourly (intra-day shape),
    # then daily, then 1.0 (pure physics). Track which days were calibrated.
    calibrated_dates: set[str] = set()

    def _calib(date_iso: str, bucket_idx: int) -> float:
        if not _v2:
            return 1.0  # kill-switch: pure physics, no measured-split calibration
        pb = physics_bucket.get((date_iso, bucket_idx), 0.0)
        mb = measured_2h.get((date_iso, bucket_idx))
        if mb is not None and pb > 1e-6:
            calibrated_dates.add(date_iso)
            return _clamp_k(mb / pb)
        pd = physics_day.get(date_iso, 0.0)
        md = measured_day.get(date_iso)
        if md is not None and pd > 1e-6:
            calibrated_dates.add(date_iso)
            return _clamp_k(md / pd)
        return 1.0

    # Pass 2 — calibrated residual per sample, grouped by date for away detection.
    # ``hp`` is the calibrated heat-pump (Daikin) slot energy we subtracted — kept
    # so we can publish its own per-(dow,hour) profile for the heat-pump heatmap.
    by_date_daytime: dict[str, list[float]] = {}
    # (local, date_iso, residual, hp, hp_dhw, hp_space)
    residual_samples: list[tuple[datetime, str, float, float, float, float]] = []

    def _dhw_frac(date_iso: str, bucket_idx: int) -> float:
        """Measured DHW share of heat-pump energy for the slot, 2h-bucket first,
        then day. Default 0.0 (all heating) when no measured split exists — the
        physics term is space-heating-shaped, so heating is the honest default."""
        f = dhw_frac_2h.get((date_iso, bucket_idx))
        if f is not None:
            return f
        f = dhw_frac_day.get(date_iso)
        return f if f is not None else 0.0

    for local, date_iso, b, load_slot, physics_slot in samples:
        k = _calib(date_iso, b)
        hp = physics_slot * k
        frac = _dhw_frac(date_iso, b)
        hp_dhw = hp * frac
        hp_space = hp - hp_dhw
        residual = max(0.0, load_slot - hp)
        residual_samples.append((local, date_iso, residual, hp, hp_dhw, hp_space))
        if 9 <= local.hour < 21:
            by_date_daytime.setdefault(date_iso, []).append(residual)

    # Away-day detection: a day is "away" when its daytime (09–21) median
    # residual is far below the population daytime median. Skip thin days.
    day_signatures = {
        d: _median(vs) for d, vs in by_date_daytime.items() if len(vs) >= 4
    }
    away_days: set[str] = set()
    if day_signatures and away_fraction > 0:
        pop_median = _median(list(day_signatures.values()))
        threshold = away_fraction * pop_median
        away_days = {d for d, sig in day_signatures.items() if sig < threshold}

    # Aggregation (away days removed) into the three tiers. ``hp_tiers`` mirrors
    # ``tiers`` for the heat-pump split so both heatmaps share the same buckets.
    tiers: dict[Any, list[float]] = {}
    hp_tiers: dict[Any, list[float]] = {}
    hp_dhw_tiers: dict[Any, list[float]] = {}
    hp_space_tiers: dict[Any, list[float]] = {}
    weekday_days: set[str] = set()
    weekend_days: set[str] = set()
    for local, date_iso, residual, hp, hp_dhw, hp_space in residual_samples:
        if date_iso in away_days:
            continue
        dow = local.weekday()
        group = "weekend" if dow >= 5 else "weekday"
        (weekend_days if dow >= 5 else weekday_days).add(date_iso)
        m = 30 if local.minute >= 30 else 0
        h = local.hour
        if _v2:  # day-of-week + weekday/weekend tiers (kill-switch off → (h,m) only)
            tiers.setdefault((dow, h, m), []).append(residual)
            tiers.setdefault((group, h, m), []).append(residual)
            for tt, val in ((hp_tiers, hp), (hp_dhw_tiers, hp_dhw), (hp_space_tiers, hp_space)):
                tt.setdefault((dow, h, m), []).append(val)
                tt.setdefault((group, h, m), []).append(val)
        tiers.setdefault((h, m), []).append(residual)
        hp_tiers.setdefault((h, m), []).append(hp)
        hp_dhw_tiers.setdefault((h, m), []).append(hp_dhw)
        hp_space_tiers.setdefault((h, m), []).append(hp_space)

    def _p75(vs: list[float]) -> float:
        if len(vs) < 2:
            return vs[0] if vs else 0.0
        return _quantiles(vs, n=4)[2]

    def _p90(vs: list[float]) -> float | None:
        """#818 — the upper tail the newsvendor charge floor wants on a banded
        tariff (under-charging for the 16–19 peak costs 25.7p/kWh vs ~2p for
        over-charging → critical ratio ≈ 0.93). Needs ≥ 8 samples or it is just
        the max of a handful of days — None then, so the lookup falls through
        to the richer (group,h,m) / (h,m) tiers instead of a p75 in disguise.
        Clamped to the observed max: the exclusive quantile EXTRAPOLATES on
        8–9 samples (review: [0.3×7, 1.0] → 1.07 > max)."""
        if len(vs) < 8:
            return None
        return min(max(vs), _quantiles(vs, n=10)[8])

    retained = [r for (_l, d, r, _hp, _hd, _hs) in residual_samples if d not in away_days]
    flat = _median(retained) if retained else (
        mean_fox_load_kwh_per_slot(limit=60) or mean_consumption_kwh_from_execution_logs(limit=2016)
    )

    profile: dict[Any, float] = {}
    spread: dict[Any, float] = {}
    spread_p90: dict[Any, float] = {}
    for key, vs in tiers.items():
        if len(vs) >= min_samples_per_bucket:
            profile[key] = _median(vs)
            spread[key] = _p75(vs)
            _q90 = _p90(vs)
            if _q90 is not None:
                spread_p90[key] = _q90

    # Heat-pump profile — same tier structure, median per bucket. Unfilled buckets
    # mean "no heat-pump signal learned there" → the lookup falls back to 0, which
    # is the honest reading (the heat pump genuinely idles in many slots).
    def _median_profile(tier_map: dict[Any, list[float]]) -> dict[Any, float]:
        return {
            key: _median(vs)
            for key, vs in tier_map.items()
            if len(vs) >= min_samples_per_bucket
        }

    hp_profile = _median_profile(hp_tiers)
    # TANK (DHW) vs HEATING (space) split of the same heat-pump energy, from the
    # measured Onecta meters (#574 item 2). Per-bucket medians won't sum exactly
    # to ``hp_profile`` (median of a sum ≠ sum of medians), but each is the honest
    # central estimate of its own component and the UI presents them as toggles.
    hp_dhw_profile = _median_profile(hp_dhw_tiers)
    hp_space_profile = _median_profile(hp_space_tiers)

    # Always fill all 48 (h, m) buckets (hour-aware fallback) so the lookup chain
    # has a guaranteed leaf below the dow/group tiers.
    hm_medians = {k: v for k, v in profile.items() if isinstance(k, tuple) and len(k) == 2}

    def _hour_aware(h: int, m: int) -> float:
        other = hm_medians.get((h, 30 if m == 0 else 0))
        if other is not None:
            return other
        neigh: list[float] = []
        for dh in (-2, -1, 1, 2):
            for nm in (0, 30):
                v = hm_medians.get(((h + dh) % 24, nm))
                if v is not None:
                    neigh.append(v)
        return _median(neigh) if neigh else flat

    for h in range(24):
        for m in (0, 30):
            if (h, m) not in profile:
                profile[(h, m)] = _hour_aware(h, m)
                spread.setdefault((h, m), profile[(h, m)])
            spread_p90.setdefault((h, m), spread[(h, m)])

    calibrated_days = len(calibrated_dates - away_days)
    physics_only_days = len(set(dates) - calibrated_dates - away_days)
    logger.info(
        "residual_profile_v2: %d samples (%d no-meteo, %d outdoor-from-daikin, %d negative-price), "
        "window=%dd; %d weekday / %d weekend days, %d away excluded; "
        "%d calibrated / %d physics-only days",
        len(samples), dropped_no_meteo, outdoor_from_daikin, dropped_negative, window_days,
        len(weekday_days), len(weekend_days), len(away_days),
        calibrated_days, physics_only_days,
    )
    return _finish({
        "profile": profile,
        "hp_profile": hp_profile,
        "hp_dhw_profile": hp_dhw_profile,
        "hp_space_profile": hp_space_profile,
        "spread": spread,
        "spread_p90": spread_p90,
        "outdoor_from_daikin_samples": outdoor_from_daikin,
        "no_outdoor_dropped_samples": dropped_no_meteo,
        "flat": float(flat),
        "away_days": sorted(away_days),
        "day_counts": {
            "weekday": len(weekday_days),
            "weekend": len(weekend_days),
            "away_excluded": len(away_days),
            "negative_excluded": dropped_negative,
            "lwt_offset_excluded": dropped_lwt_offset,
            "total": len(set(dates)),
        },
        "calibrated_days": calibrated_days,
        "physics_only_days": physics_only_days,
    })


def _hard_away_dates(cutoff_iso: str, tz: ZoneInfo) -> tuple[set[str], set[str], set[str]]:
    """#922 — local dates the household was away, from hard signals.

    Returns ``(away, return_days, non_representative)``. ``away`` = days with a
    vacation/away/travel preset in ``lp_inputs_snapshot`` (plan_date or run
    date) or a Daikin holiday flag on >= 50 % of that day's
    ``daikin_telemetry`` rows. ``return_days`` = the first day after each away
    run (heat-pump recovery pollutes it) that is not itself away.
    ``non_representative`` = days under any OTHER non-normal preset (guests):
    excluded from the history because the optimizer re-applies the preset's
    own scale (``_guests_scale``), but they are not "away" and have no return
    day. All three are excluded by the v3 builder.
    """
    away: set[str] = set()
    non_rep: set[str] = set()
    vacation_like: set[str] = set()
    cutoff_epoch = datetime.fromisoformat(cutoff_iso.replace("Z", "+00:00")).timestamp()
    with _lock:
        conn = get_connection()
        try:
            try:
                for r in conn.execute(
                    "SELECT run_at_utc, plan_date, optimization_preset FROM lp_inputs_snapshot "
                    "WHERE run_at_utc > ? AND optimization_preset IS NOT NULL",
                    (cutoff_iso,),
                ).fetchall():
                    preset = str(r["optimization_preset"] or "").strip().lower()
                    if preset in ("", "normal"):
                        continue
                    days: set[str] = set()
                    if r["plan_date"]:
                        days.add(str(r["plan_date"])[:10])
                    try:
                        ra = datetime.fromisoformat(str(r["run_at_utc"]).replace("Z", "+00:00"))
                        days.add(ra.astimezone(tz).date().isoformat())
                    except (ValueError, TypeError):
                        pass
                    if preset in ("vacation", "away", "travel"):
                        away |= days
                        vacation_like |= days
                    else:
                        non_rep |= days
            except Exception:  # noqa: BLE001 — a missing signal must not break the profile
                logger.warning("hard away: lp_inputs_snapshot read failed", exc_info=True)
            try:
                tot: dict[str, int] = {}
                hol: dict[str, int] = {}
                for r in conn.execute(
                    "SELECT fetched_at, holiday_active FROM daikin_telemetry "
                    "WHERE fetched_at > ? AND holiday_active IS NOT NULL",
                    (cutoff_epoch,),
                ).fetchall():
                    d_ = datetime.fromtimestamp(float(r["fetched_at"]), UTC).astimezone(tz).date().isoformat()
                    tot[d_] = tot.get(d_, 0) + 1
                    if int(r["holiday_active"] or 0):
                        hol[d_] = hol.get(d_, 0) + 1
                for d_, n_h in hol.items():
                    if n_h >= 2 and n_h >= 0.5 * tot.get(d_, 1):
                        away.add(d_)
                        vacation_like.add(d_)
            except Exception:  # noqa: BLE001
                logger.warning("hard away: daikin_telemetry read failed", exc_info=True)
        finally:
            conn.close()
    return_days: set[str] = set()
    for d_ in vacation_like:
        nxt = (date.fromisoformat(d_) + timedelta(days=1)).isoformat()
        if nxt not in away:
            return_days.add(nxt)
    return away, return_days, non_rep - away


def _appliance_overlay_by_slot(cutoff_iso: str) -> dict[datetime, float]:
    """#922 — measured energy of completed appliance runs per 30-min UTC slot.

    The LP adds scheduled appliance runs on top of the residual profile, so a
    completed run's ``actual_kwh`` must not stay inside the history. Spread over
    [actual_start_utc, completed_at_utc] by overlap.
    """
    out: dict[datetime, float] = {}
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT actual_start_utc, completed_at_utc, actual_kwh, duration_minutes FROM appliance_jobs "
                "WHERE actual_kwh IS NOT NULL AND actual_kwh > 0 "
                "AND actual_start_utc IS NOT NULL AND completed_at_utc IS NOT NULL "
                "AND completed_at_utc > ?",
                (cutoff_iso,),
            ).fetchall()
        except Exception:  # noqa: BLE001 — optional signal
            logger.warning("appliance overlay read failed", exc_info=True)
            rows = []
        finally:
            conn.close()
    for r in rows:
        try:
            a = datetime.fromisoformat(str(r["actual_start_utc"]).replace("Z", "+00:00")).astimezone(UTC)
            b = datetime.fromisoformat(str(r["completed_at_utc"]).replace("Z", "+00:00")).astimezone(UTC)
        except (ValueError, TypeError):
            continue
        # completed_at is when HEM NOTICED the end (hours late on average):
        # cap the window at start + the job's own duration.
        try:
            b = min(b, a + timedelta(minutes=float(r["duration_minutes"])))
        except (TypeError, ValueError):
            pass
        if b <= a:
            continue
        total_s = (b - a).total_seconds()
        t = a.replace(minute=(a.minute // 30) * 30, second=0, microsecond=0)
        while t < b:
            ov = (min(b, t + timedelta(minutes=30)) - max(a, t)).total_seconds()
            if ov > 0:
                out[t] = out.get(t, 0.0) + float(r["actual_kwh"]) * ov / total_s
            t += timedelta(minutes=30)
    return out


def _waterfill_hp(loads: list[float], hp: float) -> tuple[list[float], float]:
    """Allocate ``hp`` kWh over slot ``loads`` as the part of the load ABOVE a
    common level L (the base load is flat, the heat pump is what sticks out):
    sum(max(0, load_i - L)) = min(hp, sum(load)). Returns (hp_i, leftover) where
    leftover = hp - sum(load) when the meter says more than the house drew
    (Onecta integer quantisation) and 0 otherwise."""
    tot = sum(loads)
    if hp <= 0 or tot <= 0:
        return [0.0] * len(loads), max(0.0, hp - tot) if hp > 0 else 0.0
    if hp >= tot:
        return list(loads), hp - tot
    srt = sorted(loads, reverse=True)
    n = len(srt)
    cum = 0.0
    level = 0.0
    for k in range(1, n + 1):
        cum += srt[k - 1]
        level = (cum - hp) / k
        nxt = srt[k] if k < n else 0.0
        if level >= nxt:
            break
    level = max(0.0, level)
    return [max(0.0, l_ - level) for l_ in loads], 0.0


def _v3_slot_records(
    v3_samples: list[tuple[datetime, float, float, bool]],
    *,
    tz: ZoneInfo,
    cutoff_iso: str,
) -> dict[str, Any]:
    """#922 steps 1-3 of the v3 builder, shared with #923: aggregate samples to
    30-min slots and split each slot's load into residual + measured heat pump
    (Onecta buckets, ``telemetry_integral`` rows ignored, daily remainder,
    water-fill). Returns ``recs`` = (local, date, residual, hp, hp_dhw, hp_space,
    excluded) plus the bookkeeping sets."""
    # 1. slot aggregation (UTC slot start -> sums)
    acc: dict[datetime, list[Any]] = {}
    for ts, load_slot, phys_slot, excl in v3_samples:
        k = ts.replace(minute=(ts.minute // 30) * 30, second=0, microsecond=0)
        a = acc.get(k)
        if a is None:
            acc[k] = [load_slot, phys_slot, 1, excl]
        else:
            a[0] += load_slot
            a[1] += phys_slot
            a[2] += 1
            a[3] = a[3] or excl
    # (date, bucket) -> list of (local, load, phys, excluded)
    overlay = _appliance_overlay_by_slot(cutoff_iso)
    by_bucket: dict[tuple[str, int], list[tuple[datetime, float, float, bool]]] = {}
    for k, (sl, sp, n, ex) in acc.items():
        if n < 2:
            continue  # a single stray sample is not a slot measurement
        local = k.astimezone(tz)
        load = max(0.0, sl / n - overlay.get(k, 0.0))
        by_bucket.setdefault((local.date().isoformat(), local.hour // 2), []).append(
            (local, load, sp / n, bool(ex))
        )
    dates = sorted({d for d, _b in by_bucket})
    today_iso = datetime.now(tz).date().isoformat()

    # 2. measured Daikin energy
    rows2h: dict[tuple[str, int], dict[str, Any]] = {}
    if dates:
        for r in get_daikin_consumption_2hourly_range(dates[0], dates[-1]):
            rows2h[(str(r["date"]), int(r["bucket_idx"]))] = r
    day_total: dict[str, float] = {}
    day_dhw_frac: dict[str, float] = {}
    partial_daily: set[str] = set()
    if dates:
        for r in get_daikin_consumption_daily_range(dates[0], dates[-1]):
            t2 = float(r.get("kwh_heating") or 0.0) + float(r.get("kwh_dhw") or 0.0)
            tot = float(r.get("kwh_total") or 0.0) or t2
            d_key = str(r["date"])
            # A daily row fetched BEFORE its local day ended is a partial total
            # (the row is rewritten by the nightly sync): never trust it.
            try:
                fa = datetime.fromisoformat(str(r.get("fetched_at")).replace("Z", "+00:00"))
                if fa.tzinfo is None:
                    fa = fa.replace(tzinfo=UTC)
                day_end = datetime.combine(
                    date.fromisoformat(d_key) + timedelta(days=1), datetime.min.time(), tzinfo=tz
                )
                if fa < day_end:
                    partial_daily.add(d_key)
                    continue
            except (ValueError, TypeError):
                pass
            day_total[d_key] = tot
            if t2 > 1e-6:
                day_dhw_frac[d_key] = float(r.get("kwh_dhw") or 0.0) / t2

    # 3. per-slot-day residual + HP split
    # (local, date, residual, hp, hp_dhw, hp_space, excluded)
    recs: list[tuple[datetime, str, float, float, float, float, bool]] = []
    calibrated_dates: set[str] = set()
    scaled_days: set[str] = set()
    measured_slots: set[tuple[str, int, int]] = set()  # (date, hour, minute) in a MEASURED bucket
    for date_iso in dates:
        meas: dict[int, float] = {}
        meas_frac: dict[int, float] = {}
        model_w: dict[int, float] = {}
        model_frac: dict[int, float] = {}
        for b in range(12):
            r = rows2h.get((date_iso, b))
            if r is None:
                continue
            h_ = float(r.get("kwh_heating") or 0.0)
            d_ = float(r.get("kwh_dhw") or 0.0)
            tot_ = h_ + d_ if (h_ + d_) > 0 else float(r.get("kwh_total") or 0.0)
            frac_ = (d_ / (h_ + d_)) if (h_ + d_) > 1e-6 else 0.0
            if str(r.get("source") or "") != "telemetry_integral":
                meas[b] = tot_
                meas_frac[b] = frac_
            else:
                model_w[b] = tot_
                model_frac[b] = frac_
        others = [b for b in range(12) if b not in meas]
        phys_b = {b: sum(x[2] for x in by_bucket.get((date_iso, b), [])) for b in range(12)}
        daily = day_total.get(date_iso)
        use_daily = daily is not None and date_iso != today_iso
        if use_daily and meas and sum(meas.values()) > float(daily) + 1.0:
            # Onecta 2h buckets overshoot the day meter (integer rounding):
            # trust the day total and scale the metered buckets down.
            sc = float(daily) / sum(meas.values())
            meas = {b: v * sc for b, v in meas.items()}
            scaled_days.add(date_iso)
        hp_b: dict[int, float] = dict(meas)
        shaped: set[int] = set(meas)
        if use_daily and others:
            rem = max(0.0, float(daily) - sum(meas.values()))
            w = {b: (model_w[b] if model_w.get(b, 0.0) > 0 else phys_b.get(b, 0.0)) for b in others}
            sw = sum(w.values())
            for b in others:
                hp_b[b] = rem * (w[b] / sw if sw > 1e-9 else 1.0 / len(others))
                shaped.add(b)
        if meas or use_daily:
            calibrated_dates.add(date_iso)
        carry = 0.0  # metered HP above what the house drew in a bucket -> next bucket
        for b in range(12):
            slots = sorted(by_bucket.get((date_iso, b), []), key=lambda x: x[0])
            if len(slots) != 4:
                # incomplete (backtest rule) or a DST-transition bucket (2, 6 or 8
                # slots): no honest split, skip the bucket
                continue
            loads = [x[1] for x in slots]
            if b in shaped:
                hps, carry = _waterfill_hp(loads, hp_b[b] + carry)
                frac = meas_frac[b] if b in meas else day_dhw_frac.get(date_iso, model_frac.get(b, 0.0))
            else:
                hps = [min(x[2], x[1]) for x in slots]  # physics fallback, per slot
                frac = day_dhw_frac.get(date_iso, 0.0)
            for (local, load, _ph, excl), hp in zip(slots, hps):
                if b in shaped:
                    measured_slots.add((date_iso, local.hour, 30 if local.minute >= 30 else 0))
                hp_dhw = hp * frac
                recs.append((local, date_iso, max(0.0, load - hp), hp, hp_dhw, hp - hp_dhw, excl))

    return {
        "recs": recs, "dates": dates, "calibrated_dates": calibrated_dates,
        "scaled_days": scaled_days, "partial_daily": partial_daily,
        "measured_slots": measured_slots,
    }


def measured_residual_by_local_slot(
    first_day: date, last_day: date,
) -> dict[str, dict[tuple[int, int], tuple[float, float]]]:
    """#923 — measured ``(residual, heat_pump)`` kWh per local 30-min slot,
    ``{local_date_iso: {(hour, minute): (residual, hp)}}``, for the local days
    ``[first_day, last_day]``.

    Reuses #922's hybrid split (:func:`_v3_slot_records`: measured Onecta
    buckets, ``telemetry_integral`` model rows ignored, daily remainder,
    water-fill). Only days whose HP split is MEASURED (Onecta bucket or a
    complete daily row) are returned; physics-only days are omitted, so the
    caller never mixes a modelled heat pump into a residual. Within a day only
    slots of MEASURED buckets (metered, or shaped from a COMPLETE daily row) are
    returned; the caller drops a day missing any slot it needs."""
    tz = ZoneInfo(config.BULLETPROOF_TIMEZONE)
    start = datetime(first_day.year, first_day.month, first_day.day, tzinfo=tz).astimezone(UTC)
    nxt = last_day + timedelta(days=1)
    end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz).astimezone(UTC)
    start_iso = start.isoformat().replace("+00:00", "Z")
    end_iso = end.isoformat().replace("+00:00", "Z")
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT captured_at, load_power_kw FROM pv_realtime_history "
                "WHERE captured_at >= ? AND captured_at < ? AND load_power_kw IS NOT NULL",
                (start_iso, end_iso),
            ).fetchall()
        finally:
            conn.close()
    samples: list[tuple[datetime, float, float, bool]] = []
    for r in rows:
        try:
            ts = datetime.fromisoformat(str(r["captured_at"]).replace("Z", "+00:00"))
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
        except (ValueError, TypeError):
            continue
        samples.append((ts.astimezone(UTC), float(r["load_power_kw"]) * 0.5, 0.0, False))
    if not samples:
        return {}
    sr = _v3_slot_records(samples, tz=tz, cutoff_iso=start_iso)
    out: dict[str, dict[tuple[int, int], tuple[float, float]]] = {}
    for local, d_, res, hp, _hd, _hs, _excl in sr["recs"]:
        k_ = (local.hour, 30 if local.minute >= 30 else 0)
        if (d_, k_[0], k_[1]) not in sr["measured_slots"]:
            continue   # physics-fallback bucket (unmetered, no complete daily row): HP unknown
        out.setdefault(d_, {})[k_] = (res, hp)
    return out


def _residual_profile_v3_build(
    v3_samples: list[tuple[datetime, float, float, bool]],
    *,
    tz: ZoneInfo,
    window_days: int,
    min_samples: int,
    statistic: str,
    dow_shrink: float,
    hard_away: bool,
    away_fraction: float,
    cutoff_iso: str,
    anchor_utc: datetime,
    outdoor_from_daikin: int,
    dropped_no_meteo: int,
    dropped_negative: int,
    dropped_lwt_offset: int,
) -> dict[str, Any]:
    """#922 residual-load profile v3 — same return shape as the v2 builder.

    Differences from v2 (see the story / the ``loadbt`` backtest):

    * Samples are first aggregated to 30-min UTC slots (mean of the sampled
      power x 0.5 h), so every number below is a per-SLOT energy and the tier
      counts are slot-days (not ~10 samples per slot).
    * Heat-pump energy per local 2h bucket: measured Onecta buckets only
      (``telemetry_integral`` rows are a weather-curve model, not a meter). Model
      / missing buckets get ``daily measured - sum(Onecta buckets)`` spread over
      them by model weight; no (complete) daily row -> the physics estimate.
      Bucket HP is placed in its slots by water-filling (the part of the load
      above a common level), so a steady HP draw is not clipped into phantom
      residual.
    * Central statistic ``mean`` | ``median``; weekday tiers shrunk toward the
      all-days profile: ``w * dow + (1 - w) * all``.
    * Hard away exclusion (preset / holiday / return day) + the 0.4 heuristic.
    """
    from statistics import mean as _mean, median as _median, quantiles as _quantiles

    stat_fn = _mean if statistic == "mean" else _median

    _sr = _v3_slot_records(v3_samples, tz=tz, cutoff_iso=cutoff_iso)
    recs, dates = _sr["recs"], _sr["dates"]
    calibrated_dates, scaled_days, partial_daily = (
        _sr["calibrated_dates"], _sr["scaled_days"], _sr["partial_daily"])

    # 4. away days: hard signals + the 0.4 x median heuristic as fallback
    by_date_daytime: dict[str, list[float]] = {}
    for local, d_, res, *_rest in recs:
        if 9 <= local.hour < 21:
            by_date_daytime.setdefault(d_, []).append(res)
    away_hard: set[str] = set()
    return_days: set[str] = set()
    non_rep: set[str] = set()
    if hard_away:
        away_hard, return_days, non_rep = _hard_away_dates(cutoff_iso, tz)
    heuristic: set[str] = set()
    sigs = {d_: _median(vs) for d_, vs in by_date_daytime.items() if len(vs) >= 4}
    if sigs and away_fraction > 0:
        thr = away_fraction * _median(list(sigs.values()))
        heuristic = {d_ for d_, sg in sigs.items() if sg < thr}
    away_all = (away_hard | return_days | heuristic) & set(dates)
    non_rep = non_rep & set(dates) - away_all
    excluded_days = away_all | non_rep

    # 5. tiers
    tiers: dict[Any, list[float]] = {}
    hp_tiers: dict[Any, list[float]] = {}
    hp_dhw_tiers: dict[Any, list[float]] = {}
    hp_space_tiers: dict[Any, list[float]] = {}
    weekday_days: set[str] = set()
    weekend_days: set[str] = set()
    retained: list[float] = []
    for local, d_, res, hp, hp_d, hp_s, excl in recs:
        if d_ in excluded_days or excl:
            continue
        dow = local.weekday()
        group = "weekend" if dow >= 5 else "weekday"
        (weekend_days if dow >= 5 else weekday_days).add(d_)
        m = 30 if local.minute >= 30 else 0
        h = local.hour
        retained.append(res)
        for key in ((dow, h, m), (group, h, m), (h, m)):
            tiers.setdefault(key, []).append(res)
            hp_tiers.setdefault(key, []).append(hp)
            hp_dhw_tiers.setdefault(key, []).append(hp_d)
            hp_space_tiers.setdefault(key, []).append(hp_s)

    def _p75(vs: list[float]) -> float:
        if len(vs) < 2:
            return vs[0] if vs else 0.0
        return _quantiles(vs, n=4)[2]

    def _p90(vs: list[float]) -> float | None:
        if len(vs) < 8:
            return None
        return min(max(vs), _quantiles(vs, n=10)[8])

    flat = stat_fn(retained) if retained else (
        mean_fox_load_kwh_per_slot(limit=60) or mean_consumption_kwh_from_execution_logs(limit=2016)
    )

    w_dow = dow_shrink
    profile: dict[Any, float] = {}
    spread: dict[Any, float] = {}
    spread_p90: dict[Any, float] = {}
    # Spread = centre + (quantile - MEDIAN of the same tier): the scenario gap
    # stays continuous when the centre is the mean (a slot whose mean >= p75 no
    # longer collapses to "no spread" and the flat factor).
    def _gaps(vs: list[float]) -> tuple[float, float | None]:
        med = _median(vs)
        q90 = _p90(vs)
        return max(0.0, _p75(vs) - med), (None if q90 is None else max(0.0, q90 - med))

    all_stat: dict[Any, float] = {}
    all_gap: dict[Any, tuple[float, float | None]] = {}
    for key, vs in tiers.items():
        if len(key) == 2 and len(vs) >= min_samples:
            all_stat[key] = stat_fn(vs)
            all_gap[key] = _gaps(vs)
    for key, vs in tiers.items():
        if len(vs) < min_samples:
            continue
        g75, g90 = _gaps(vs)
        if len(key) == 2:
            profile[key] = all_stat[key]
        else:
            base = (key[1], key[2])
            if base in all_stat:
                profile[key] = w_dow * stat_fn(vs) + (1.0 - w_dow) * all_stat[base]
                a75, a90 = all_gap[base]
                g75 = w_dow * g75 + (1.0 - w_dow) * a75
                if g90 is not None and a90 is not None:
                    g90 = w_dow * g90 + (1.0 - w_dow) * a90
                else:
                    g90 = None
            else:
                profile[key] = stat_fn(vs)
        spread[key] = profile[key] + g75
        if g90 is not None:
            spread_p90[key] = profile[key] + max(g90, g75)

    def _stat_profile(tier_map: dict[Any, list[float]]) -> dict[Any, float]:
        return {k: stat_fn(vs) for k, vs in tier_map.items() if len(vs) >= min_samples}

    hp_profile = _stat_profile(hp_tiers)
    hp_dhw_profile = _stat_profile(hp_dhw_tiers)
    hp_space_profile = _stat_profile(hp_space_tiers)

    hm_stats = {k: v for k, v in profile.items() if len(k) == 2}

    def _hour_aware(h: int, m: int) -> float:
        other = hm_stats.get((h, 30 if m == 0 else 0))
        if other is not None:
            return other
        neigh = [
            hm_stats[((h + dh) % 24, nm)]
            for dh in (-2, -1, 1, 2) for nm in (0, 30)
            if ((h + dh) % 24, nm) in hm_stats
        ]
        return _median(neigh) if neigh else float(flat)

    for h in range(24):
        for m in (0, 30):
            if (h, m) not in profile:
                profile[(h, m)] = _hour_aware(h, m)
                spread.setdefault((h, m), profile[(h, m)])
            spread_p90.setdefault((h, m), spread[(h, m)])

    calibrated_days = len(calibrated_dates - excluded_days)
    physics_only_days = len(set(dates) - calibrated_dates - excluded_days)
    logger.info(
        "residual_profile_v3: %d slots, window=%dd, stat=%s shrink=%.2f; %d weekday / %d weekend days, "
        "%d excluded (%d hard-away, %d return, %d heuristic); %d measured-HP / %d physics-only days",
        len(recs), window_days, statistic, dow_shrink, len(weekday_days), len(weekend_days),
        len(excluded_days), len(away_hard), len(return_days), len(heuristic),
        calibrated_days, physics_only_days,
    )
    return {
        "profile": profile,
        "hp_profile": hp_profile,
        "hp_dhw_profile": hp_dhw_profile,
        "hp_space_profile": hp_space_profile,
        "spread": spread,
        "spread_p90": spread_p90,
        "outdoor_from_daikin_samples": outdoor_from_daikin,
        "no_outdoor_dropped_samples": dropped_no_meteo,
        "flat": float(flat),
        "away_days": sorted(away_all),
        "non_representative_days": sorted(non_rep),
        "daily_partial_days": sorted(partial_daily & set(dates)),
        "daily_scaled_days": sorted(scaled_days),
        "away_hard_days": sorted(away_hard & set(dates)),
        "return_days": sorted(return_days & set(dates)),
        "version": 3,
        "statistic": statistic,
        "dow_shrink": dow_shrink,
        "day_counts": {
            "weekday": len(weekday_days),
            "weekend": len(weekend_days),
            "away_excluded": len(away_all),
            "non_representative_excluded": len(non_rep),
            "negative_excluded": dropped_negative,
            "lwt_offset_excluded": dropped_lwt_offset,
            "total": len(set(dates)),
        },
        "calibrated_days": calibrated_days,
        "physics_only_days": physics_only_days,
    }


def lookup_residual_kwh(profile_obj: dict[str, Any], dow: int, h: int, m: int) -> float:
    """Resolve the residual kWh for a slot from a :func:`residual_load_profile_v2`
    object, applying the fallback hierarchy ONCE so every caller is identical:
    ``(dow, h, m)`` → ``(group, h, m)`` → ``(h, m)`` → ``flat``."""
    prof = profile_obj.get("profile", {})
    group = "weekend" if dow >= 5 else "weekday"
    for key in ((dow, h, m), (group, h, m), (h, m)):
        v = prof.get(key)
        if v is not None:
            return float(v)
    return float(profile_obj.get("flat", 0.0))


def lookup_hp_component_kwh(
    profile_obj: dict[str, Any], dow: int, h: int, m: int, *, component: str = "hp_profile"
) -> float:
    """Resolve a heat-pump component kWh for a slot from a
    :func:`residual_load_profile_v2` object, same fallback hierarchy as
    :func:`lookup_residual_kwh`. ``component`` selects the series:
    ``hp_profile`` (combined), ``hp_dhw_profile`` (tank), or
    ``hp_space_profile`` (space heating). Returns 0.0 when no signal was learned
    for the slot (honest — the pump idles often)."""
    hp = profile_obj.get(component, {})
    group = "weekend" if dow >= 5 else "weekday"
    for key in ((dow, h, m), (group, h, m), (h, m)):
        v = hp.get(key)
        if v is not None:
            return float(v)
    return 0.0


def lookup_hp_kwh(profile_obj: dict[str, Any], dow: int, h: int, m: int) -> float:
    """Combined heat-pump (Daikin) kWh for a slot — see
    :func:`lookup_hp_component_kwh`."""
    return lookup_hp_component_kwh(profile_obj, dow, h, m, component="hp_profile")


def lookup_residual_spread_kwh(profile_obj: dict[str, Any], dow: int, h: int, m: int) -> float:
    """The p75 spread for a slot (same hierarchy as :func:`lookup_residual_kwh`).
    Returns 0.0 when no spread is known (caller falls back to the flat scenario
    factor)."""
    sp = profile_obj.get("spread", {})
    group = "weekend" if dow >= 5 else "weekday"
    for key in ((dow, h, m), (group, h, m), (h, m)):
        v = sp.get(key)
        if v is not None:
            return float(v)
    return 0.0


def lookup_residual_quantile_kwh(
    profile_obj: dict[str, Any], dow: int, h: int, m: int, quantile: str = "p75"
) -> float:
    """#818 — a named quantile of the residual load for a slot: ``p50`` (the
    median the LP plans against), ``p75`` (the legacy scenario spread) or
    ``p90`` (the upper tail for expensive bands on a banded tariff). Same
    fallback hierarchy as :func:`lookup_residual_kwh`; ``p90`` falls back to
    the ``p75`` tier when the profile predates it or the bucket is thin."""
    q = str(quantile or "p75").lower()
    if q in ("p50", "median"):
        return lookup_residual_kwh(profile_obj, dow, h, m)
    if q == "p90":
        sp = profile_obj.get("spread_p90") or {}
        group = "weekend" if dow >= 5 else "weekday"
        for key in ((dow, h, m), (group, h, m), (h, m)):
            v = sp.get(key)
            if v is not None:
                return float(v)
    return lookup_residual_spread_kwh(profile_obj, dow, h, m)


def half_hourly_load_profile_kwh(
    limit: int = 2016,
    *,
    window_days: int = 30,
) -> dict[tuple[int, int], float]:
    """Return per-(hour, minute) MEDIAN load (kWh per 30-min slot) from
    ``pv_realtime_history.load_power_kw`` measurements.

    S10.9 (#176): switched from ``execution_log.consumption_kwh`` (which is
    100% ``source='estimated'`` and defaults to ~0.4 kWh/slot fallback) to the
    real Fox telemetry sampled in ``pv_realtime_history``. Audit on prod
    showed the estimated-source profile overestimating real load by ~80% on
    average — the LP was over-provisioning import/charge based on noise.

    Half-hour bucket granularity (S10.8 / #175). Median per bucket is robust
    to occasional spikes (cooking, EV charge) so a couple of cold-snap days
    don't bias the prior. Falls back to the flat mean for buckets with no
    data. Returns ``{(hour, minute): kWh_per_slot}`` where minute ∈ {0, 30}.

    The ``limit`` arg is kept for API compatibility; the window-days cap is
    the actual filter (samples older than ``window_days`` are excluded).
    """
    cutoff_iso = (datetime.now(UTC) - timedelta(days=window_days)).isoformat().replace("+00:00", "Z")
    buckets: dict[tuple[int, int], list[float]] = {}
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT captured_at, load_power_kw
                   FROM pv_realtime_history
                   WHERE captured_at > ? AND load_power_kw IS NOT NULL""",
                (cutoff_iso,),
            )
            from datetime import datetime as _dt
            for row in cur.fetchall():
                ts_str = row["captured_at"]
                kw = float(row["load_power_kw"])
                try:
                    ts = _dt.fromisoformat(str(ts_str).replace("Z", "+00:00"))
                    local = ts.astimezone(ZoneInfo(config.BULLETPROOF_TIMEZONE))
                except (ValueError, TypeError):
                    continue
                minute_bucket = 30 if local.minute >= 30 else 0
                key = (local.hour, minute_bucket)
                # Convert instantaneous kW to kWh per 30-min slot (each sample
                # represents the instantaneous power; slot energy = mean kW * 0.5h).
                buckets.setdefault(key, []).append(kw * 0.5)
        finally:
            conn.close()

    # Robust per-bucket median; fall back to global median if a bucket is empty.
    all_vals = [v for vs in buckets.values() for v in vs]
    if all_vals:
        all_vals.sort()
        global_fallback = all_vals[len(all_vals) // 2]
    else:
        global_fallback = mean_consumption_kwh_from_execution_logs(limit=limit)

    profile: dict[tuple[int, int], float] = {}
    for h in range(24):
        for m in (0, 30):
            key = (h, m)
            vs = buckets.get(key, [])
            if vs:
                vs_sorted = sorted(vs)
                profile[key] = vs_sorted[len(vs_sorted) // 2]
            else:
                profile[key] = global_fallback
    return profile


def estimate_dhw_standing_loss_c_per_hour_p50(
    *,
    limit: int = 2016,
    max_gap_hours: float = 8.0,
) -> float | None:
    """Median tank cooldown °C/h when DHW heating is off, from execution_log (#24).

    Uses consecutive log rows (time-ordered) where ``daikin_tank_power_on == 0`` and both
    rows have ``daikin_tank_temp``. Skips gaps longer than *max_gap_hours* and samples where
    the tank is warming. Returns None if there are fewer than three usable cooldown rates.

    Requires accurate ``daikin_tank_power_on`` in logs (not a constant).
    """
    from statistics import median

    rows = get_execution_logs(limit=limit)
    if len(rows) < 2:
        return None
    chrono = list(reversed(rows))

    def _parse_ts(ts: str) -> datetime | None:
        try:
            return datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None

    rates: list[float] = []
    for i in range(len(chrono) - 1):
        a, b = chrono[i], chrono[i + 1]
        if a.get("daikin_tank_power_on") != 0:
            continue
        if b.get("daikin_tank_power_on") != 0:
            continue
        ta = a.get("daikin_tank_temp")
        tb = b.get("daikin_tank_temp")
        if ta is None or tb is None:
            continue
        tsa = _parse_ts(a.get("timestamp") or "")
        tsb = _parse_ts(b.get("timestamp") or "")
        if tsa is None or tsb is None:
            continue
        dt_h = (tsb - tsa).total_seconds() / 3600.0
        if dt_h <= 0 or dt_h > max_gap_hours:
            continue
        dtemp = float(tb) - float(ta)
        if dtemp > 0.05:
            continue
        rate = -dtemp / dt_h
        if 0 < rate < 5.0:
            rates.append(rate)

    if len(rates) < 3:
        return None
    return float(median(rates))


def log_execution(row: dict[str, Any]) -> None:
    cols = [
        "timestamp",
        "consumption_kwh",
        "agile_price_pence",
        "svt_shadow_price_pence",
        "fixed_shadow_price_pence",
        "cost_realised_pence",
        "cost_svt_shadow_pence",
        "cost_fixed_shadow_pence",
        "delta_vs_svt_pence",
        "delta_vs_fixed_pence",
        "soc_percent",
        "fox_mode",
        "daikin_lwt_offset",
        "daikin_tank_temp",
        "daikin_tank_target",
        "daikin_tank_power_on",
        "daikin_powerful_mode",
        "daikin_room_temp",
        "daikin_outdoor_temp",
        "daikin_lwt",
        "forecast_temp_c",
        "forecast_solar_kw",
        "forecast_heating_demand",
        "slot_kind",
        "source",
    ]
    values = [row.get(c) for c in cols]
    placeholders = ",".join("?" * len(cols))
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                f"INSERT INTO execution_log ({','.join(cols)}) VALUES ({placeholders})",
                values,
            )
            conn.commit()
        finally:
            conn.close()


def log_action(
    *,
    device: str,
    action: str,
    params: dict[str, Any] | None,
    result: str,
    trigger: str,
    error_msg: str | None = None,
    slot_kind: str | None = None,
    agile_price_at_time: float | None = None,
    started_at: str | None = None,
    completed_at: str | None = None,
    duration_ms: int | None = None,
    actor: str | None = None,
) -> None:
    """Append one row to action_log.

    The canonical single-timestamp call shape is unchanged; the four
    extended args (started_at, completed_at, duration_ms, actor) are
    populated only by :func:`log_action_timed` when duration tracking
    matters. Left nullable so legacy callers + the fast-path notification
    emitter stay wire-compatible.
    """
    ts = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO action_log
                   (timestamp, device, action, params, result, error_msg, trigger,
                    slot_kind, agile_price_at_time,
                    started_at, completed_at, duration_ms, actor)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    ts,
                    device,
                    action,
                    json.dumps(params or {}),
                    result,
                    error_msg,
                    trigger,
                    slot_kind,
                    agile_price_at_time,
                    started_at,
                    completed_at,
                    duration_ms,
                    actor,
                ),
            )
            conn.commit()
        finally:
            conn.close()


@contextlib.contextmanager
def log_action_timed(
    *,
    device: str,
    action: str,
    params: dict[str, Any] | None,
    trigger: str,
    actor: str | None = None,
    slot_kind: str | None = None,
    agile_price_at_time: float | None = None,
) -> Any:
    """Context manager that times an action block and writes a single
    action_log row on exit with started_at / completed_at / duration_ms.

    Usage:

        with db.log_action_timed(
            device="foxess", action="set_work_mode",
            params={"mode": "Self Use"}, trigger="mcp", actor="mcp",
        ):
            fox.set_work_mode("Self Use")

    On a raised exception the row is still written with ``result="failure"``
    and ``error_msg`` set, then the exception re-propagates — so callers get
    duration tracking for the failure path too.
    """
    import time as _time
    started_mono = _time.monotonic()
    started_iso = datetime.now(UTC).isoformat()
    try:
        yield
    except Exception as e:
        completed_iso = datetime.now(UTC).isoformat()
        elapsed_ms = int((_time.monotonic() - started_mono) * 1000)
        log_action(
            device=device,
            action=action,
            params=params,
            result="failure",
            trigger=trigger,
            error_msg=str(e)[:500],
            slot_kind=slot_kind,
            agile_price_at_time=agile_price_at_time,
            started_at=started_iso,
            completed_at=completed_iso,
            duration_ms=elapsed_ms,
            actor=actor,
        )
        raise
    completed_iso = datetime.now(UTC).isoformat()
    elapsed_ms = int((_time.monotonic() - started_mono) * 1000)
    log_action(
        device=device,
        action=action,
        params=params,
        result="success",
        trigger=trigger,
        slot_kind=slot_kind,
        agile_price_at_time=agile_price_at_time,
        started_at=started_iso,
        completed_at=completed_iso,
        duration_ms=elapsed_ms,
        actor=actor,
    )


def get_recent_triggers(limit: int = 20, exclude_triggers: list[str] | None = None) -> list[dict[str, Any]]:
    """Recent action_log rows for the cockpit 'Recent triggers' strip.

    Default filter excludes heartbeat + notification noise so the user
    sees meaningful events: manual writes, plan proposes, scheduler cron
    fires. Returns newest-first; ``duration_ms`` is null for rows written
    via the fast-path log_action (e.g. notification dispatch).
    """
    if exclude_triggers is None:
        exclude_triggers = ["heartbeat", "notification"]
    with _lock:
        conn = get_connection()
        try:
            placeholders = ",".join("?" for _ in exclude_triggers) if exclude_triggers else ""
            where = f"WHERE trigger NOT IN ({placeholders})" if placeholders else ""
            cur = conn.execute(
                f"""SELECT id, timestamp, device, action, params, result, error_msg, trigger,
                           slot_kind, agile_price_at_time, started_at, completed_at, duration_ms, actor
                    FROM action_log
                    {where}
                    ORDER BY timestamp DESC
                    LIMIT ?""",
                (*exclude_triggers, int(limit)),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def log_optimizer_run(row: dict[str, Any]) -> int:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT INTO optimizer_log
                   (run_at, rates_count, cheap_slots, peak_slots, standard_slots, negative_slots,
                    target_vwap, actual_agile_mean, battery_warning, strategy_summary,
                    fox_schedule_uploaded, daikin_actions_count)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    row.get("run_at"),
                    row.get("rates_count"),
                    row.get("cheap_slots"),
                    row.get("peak_slots"),
                    row.get("standard_slots"),
                    row.get("negative_slots"),
                    row.get("target_vwap"),
                    row.get("actual_agile_mean"),
                    1 if row.get("battery_warning") else 0,
                    row.get("strategy_summary"),
                    1 if row.get("fox_schedule_uploaded") else 0,
                    row.get("daikin_actions_count"),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def save_daily_target(row: dict[str, Any]) -> None:
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO daily_targets
                   (date, target_vwap, estimated_total_kwh, estimated_cost_pence,
                    cheap_threshold, peak_threshold, forecast_min_temp_c, forecast_max_temp_c,
                    forecast_total_solar_kwh, strategy_summary)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(date) DO UPDATE SET target_vwap=excluded.target_vwap,
                     estimated_total_kwh=excluded.estimated_total_kwh,
                     estimated_cost_pence=excluded.estimated_cost_pence,
                     cheap_threshold=excluded.cheap_threshold,
                     peak_threshold=excluded.peak_threshold,
                     forecast_min_temp_c=excluded.forecast_min_temp_c,
                     forecast_max_temp_c=excluded.forecast_max_temp_c,
                     forecast_total_solar_kwh=excluded.forecast_total_solar_kwh,
                     strategy_summary=excluded.strategy_summary""",
                (
                    row["date"],
                    row.get("target_vwap"),
                    row.get("estimated_total_kwh"),
                    row.get("estimated_cost_pence"),
                    row.get("cheap_threshold"),
                    row.get("peak_threshold"),
                    row.get("forecast_min_temp_c"),
                    row.get("forecast_max_temp_c"),
                    row.get("forecast_total_solar_kwh"),
                    row.get("strategy_summary"),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def get_daily_target(d: date | str) -> dict[str, Any] | None:
    key = d.isoformat() if isinstance(d, date) else str(d)
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("SELECT * FROM daily_targets WHERE date = ?", (key,))
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def get_execution_logs(
    from_ts: str | None = None,
    to_ts: str | None = None,
    limit: int = 500,
) -> list[dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            q = "SELECT * FROM execution_log WHERE 1=1"
            args: list[Any] = []
            if from_ts:
                q += " AND timestamp >= ?"
                args.append(from_ts)
            if to_ts:
                q += " AND timestamp <= ?"
                args.append(to_ts)
            q += " ORDER BY timestamp DESC LIMIT ?"
            args.append(limit)
            cur = conn.execute(q, args)
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_action_logs(
    device: str | None = None,
    trigger: str | None = None,
    limit: int = 200,
    since: str | None = None,
    action: str | None = None,
    result: str | None = None,
) -> list[dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            q = "SELECT * FROM action_log WHERE 1=1"
            args: list[Any] = []
            if device:
                q += " AND device = ?"
                args.append(device)
            if trigger:
                q += " AND trigger = ?"
                args.append(trigger)
            if action:
                q += " AND action = ?"
                args.append(action)
            if result:
                q += " AND result = ?"
                args.append(result)
            if since:
                q += " AND timestamp >= ?"
                args.append(since)
            q += " ORDER BY timestamp DESC LIMIT ?"
            args.append(limit)
            cur = conn.execute(q, args)
            rows = []
            for r in cur.fetchall():
                d = dict(r)
                try:
                    d["params"] = json.loads(d["params"] or "{}")
                except json.JSONDecodeError:
                    d["params"] = {}
                rows.append(d)
            return rows
        finally:
            conn.close()


def get_optimizer_logs(limit: int = 50) -> list[dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM optimizer_log ORDER BY run_at DESC LIMIT ?", (limit,)
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def save_fox_schedule_state(groups: list[dict[str, Any]], enabled: bool = True) -> None:
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO fox_schedule_state (uploaded_at, groups_json, enabled, verified_at)
                   VALUES (?, ?, ?, ?)""",
                (now, json.dumps(groups), 1 if enabled else 0, now),
            )
            conn.commit()
        finally:
            conn.close()


def save_fox_schedule_intent(
    groups: list[dict[str, Any]], *, upload_ok: bool, error_msg: str | None = None
) -> None:
    """Record what the LP wanted on the hardware, landed or not (#779).

    Called on EVERY upload attempt. ``fox_schedule_state`` deliberately keeps
    recording successes only — the heartbeat re-upload and the in-flight bridge
    both read it as "a schedule that is actually applied", and feeding them a
    never-applied plan would be a different bug.
    """
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO fox_schedule_intent
                   (intended_at, groups_json, upload_ok, error_msg)
                   VALUES (?, ?, ?, ?)""",
                (now, json.dumps(groups), 1 if upload_ok else 0, error_msg),
            )
            conn.commit()
        finally:
            conn.close()


def get_latest_fox_schedule_intent() -> dict[str, Any] | None:
    """Most recent upload attempt, with ``groups`` parsed. None before the first.

    Degrades to ``None`` if the table is absent rather than raising: this feeds
    the drift endpoint, and a diagnostic surface that 500s during an incident
    is worse than one that falls back to the older baseline.
    """
    with _lock:
        conn = get_connection()
        try:
            try:
                cur = conn.execute(
                    "SELECT * FROM fox_schedule_intent ORDER BY id DESC LIMIT 1"
                )
            except sqlite3.OperationalError:
                return None
            r = cur.fetchone()
            if not r:
                return None
            d = dict(r)
            try:
                d["groups"] = json.loads(d["groups_json"])
            except json.JSONDecodeError:
                d["groups"] = []
            return d
        finally:
            conn.close()


def get_recent_fox_schedule_states(limit: int = 6) -> list[dict[str, Any]]:
    """Last *limit* schedule-state rows, newest first, with parsed ``groups``.

    The in-flight bridge (#693) walks these to find the schedule that was in
    force at the current slot's start — looking back past a boot-time
    safe-defaults wipe row (disabled/empty) that postdates the slot start.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM fox_schedule_state ORDER BY id DESC LIMIT ?",
                (int(limit),),
            )
            out = []
            for r in cur.fetchall():
                d = dict(r)
                try:
                    d["groups"] = json.loads(d["groups_json"])
                except json.JSONDecodeError:
                    d["groups"] = []
                out.append(d)
            return out
        finally:
            conn.close()


def get_latest_fox_schedule_state() -> dict[str, Any] | None:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM fox_schedule_state ORDER BY id DESC LIMIT 1"
            )
            r = cur.fetchone()
            if not r:
                return None
            d = dict(r)
            try:
                d["groups"] = json.loads(d["groups_json"])
            except json.JSONDecodeError:
                d["groups"] = []
            return d
        finally:
            conn.close()


def acknowledge_warning(warning_key: str) -> None:
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO acknowledged_warnings (warning_key, acknowledged_at)
                   VALUES (?, ?)
                   ON CONFLICT(warning_key) DO UPDATE SET acknowledged_at=excluded.acknowledged_at""",
                (warning_key, now),
            )
            conn.commit()
        finally:
            conn.close()


def is_warning_acknowledged(warning_key: str) -> bool:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT 1 FROM acknowledged_warnings WHERE warning_key = ?",
                (warning_key,),
            )
            return cur.fetchone() is not None
        finally:
            conn.close()


def clear_warning(warning_key: str) -> None:
    """Remove a previously-acknowledged warning so it can re-fire.

    Used when the underlying condition recovers — e.g. Fox scheduler flag
    flips back to True after being False — so the next failure today gets
    a fresh notification rather than silently inheriting the prior ack.
    """
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "DELETE FROM acknowledged_warnings WHERE warning_key = ?",
                (warning_key,),
            )
            conn.commit()
        finally:
            conn.close()


@dataclass
class OctopusFetchState:
    last_success_at: str | None
    last_attempt_at: str | None
    consecutive_failures: int
    survival_mode_since: str | None
    failure_streak_started_at: str | None = None


def get_octopus_fetch_state() -> OctopusFetchState:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("SELECT * FROM octopus_fetch_state WHERE id = 1")
            r = cur.fetchone()
            if not r:
                return OctopusFetchState(None, None, 0, None, None)
            streak = None
            try:
                streak = r["failure_streak_started_at"]
            except (KeyError, IndexError):
                streak = None
            return OctopusFetchState(
                r["last_success_at"],
                r["last_attempt_at"],
                int(r["consecutive_failures"] or 0),
                r["survival_mode_since"],
                streak,
            )
        finally:
            conn.close()


def update_octopus_fetch_state(
    *,
    last_success_at: str | None = None,
    last_attempt_at: str | None = None,
    consecutive_failures: int | None = None,
    survival_mode_since: str | None = None,
    failure_streak_started_at: str | None = None,
    clear_failure_streak: bool = False,
) -> None:
    with _lock:
        conn = get_connection()
        try:
            parts = []
            args: list[Any] = []
            if last_success_at is not None:
                parts.append("last_success_at = ?")
                args.append(last_success_at)
            if last_attempt_at is not None:
                parts.append("last_attempt_at = ?")
                args.append(last_attempt_at)
            if consecutive_failures is not None:
                parts.append("consecutive_failures = ?")
                args.append(consecutive_failures)
            if survival_mode_since is not None:
                parts.append("survival_mode_since = ?")
                args.append(survival_mode_since)
            if failure_streak_started_at is not None:
                parts.append("failure_streak_started_at = ?")
                args.append(failure_streak_started_at)
            if clear_failure_streak:
                parts.append("failure_streak_started_at = NULL")
            if parts:
                q = "UPDATE octopus_fetch_state SET " + ", ".join(parts) + " WHERE id = 1"
                conn.execute(q, args)
                conn.commit()
        finally:
            conn.close()


def _parse_action_time_utc(s: str) -> datetime:
    x = str(s).replace("Z", "+00:00")
    dt = datetime.fromisoformat(x)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _now_utc() -> datetime:
    """Wall clock for replan preservation tests (monkeypatch target)."""
    return datetime.now(UTC)


def _preserve_daikin_pending_ids_for_replan(plan_date: str) -> set[int]:
    """Row ids that must survive clear_actions before a replan (issue #27).

    * Pending **restore** rows referenced by an **active** main action (otherwise the
      post-shutdown restore disappears while the commanded state is still active).
    * Pending main actions in ``[start, end)`` (MPC can run before heartbeat marks them
      ``active``) plus their paired restore row, if any.
    * Issue #382 — pending **restore** rows whose ``start_time`` is within
      ``RESTORE_PRESERVE_LEAD_MINUTES`` of now, regardless of parent status.
      The 2026-05-21 incident showed the existing rules don't cover a
      restore whose parent has already failed/completed: the parent isn't
      ``active`` (rule #1 misses) and the restore window itself hasn't
      started (rule #2 misses). Without a third rule the LP-replan sweep
      deletes an imminent restore and the next solve doesn't necessarily
      re-emit one (it may see "tank already off, fine" and never command
      the recovery), leaving the tank to drain.
    """
    from .config import config as _cfg
    now_utc = _now_utc()
    lead_minutes = float(getattr(_cfg, "RESTORE_PRESERVE_LEAD_MINUTES", 10.0))
    lead_cutoff = now_utc + timedelta(minutes=lead_minutes) if lead_minutes > 0 else None
    preserve: set[int] = set()
    for r in get_actions_for_plan_date(plan_date, device="daikin"):
        st = r.get("status") or ""
        if st == "active" and r.get("restore_action_id"):
            preserve.add(int(r["restore_action_id"]))
        if st != "pending":
            continue
        try:
            start = _parse_action_time_utc(str(r["start_time"]))
            end = _parse_action_time_utc(str(r["end_time"]))
        except (ValueError, KeyError, TypeError):
            continue
        if start <= now_utc < end:
            preserve.add(int(r["id"]))
            rid = r.get("restore_action_id")
            if rid is not None:
                preserve.add(int(rid))
        if (
            lead_cutoff is not None
            and r.get("action_type") == "restore"
            and start <= lead_cutoff
        ):
            preserve.add(int(r["id"]))
    return preserve


def _preserve_daikin_pending_ids_in_range(
    start_utc_iso: str, end_utc_iso: str
) -> set[int]:
    """Range variant of :func:`_preserve_daikin_pending_ids_for_replan`.

    Active-row restore pointers are scanned globally (not range-filtered) because
    an in-flight action's *restore* row typically falls ahead of ``now`` and is
    therefore inside the rolling clear window even when the active row itself is
    not. In-flight pending preservation scans only the pending rows whose
    ``start_time`` falls in ``[start_utc_iso, end_utc_iso)``.

    Issue #382 — additionally preserves pending ``restore`` rows whose
    ``start_time`` is within ``RESTORE_PRESERVE_LEAD_MINUTES`` of now,
    regardless of parent state. See the docstring on
    :func:`_preserve_daikin_pending_ids_for_replan` for the rationale.
    """
    from .config import config as _cfg
    now_utc = _now_utc()
    lead_minutes = float(getattr(_cfg, "RESTORE_PRESERVE_LEAD_MINUTES", 10.0))
    lead_cutoff = now_utc + timedelta(minutes=lead_minutes) if lead_minutes > 0 else None
    preserve: set[int] = set()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT restore_action_id FROM action_schedule
                   WHERE device = 'daikin' AND status = 'active'
                         AND restore_action_id IS NOT NULL"""
            )
            for row in cur.fetchall():
                rid = row["restore_action_id"] if hasattr(row, "keys") else row[0]
                if rid is not None:
                    preserve.add(int(rid))

            cur = conn.execute(
                """SELECT id, start_time, end_time, restore_action_id, action_type
                   FROM action_schedule
                   WHERE device = 'daikin' AND status = 'pending'
                         AND start_time >= ? AND start_time < ?""",
                (start_utc_iso, end_utc_iso),
            )
            for row in cur.fetchall():
                try:
                    start = _parse_action_time_utc(str(row["start_time"]))
                    end = _parse_action_time_utc(str(row["end_time"]))
                except (ValueError, KeyError, TypeError):
                    continue
                if start <= now_utc < end:
                    preserve.add(int(row["id"]))
                    rid = row["restore_action_id"]
                    if rid is not None:
                        preserve.add(int(rid))
                if (
                    lead_cutoff is not None
                    and row["action_type"] == "restore"
                    and start <= lead_cutoff
                ):
                    preserve.add(int(row["id"]))
        finally:
            conn.close()
    return preserve


def clear_actions_for_date(plan_date: str, device: str | None = None) -> None:
    """Remove pending actions for a plan date (before re-optimizing).

    Daikin: does **not** delete pending rows still needed for in-flight execution — see
    :func:`_preserve_daikin_pending_ids_for_replan`.
    """
    preserve_ids: set[int] = set()
    if device == "daikin":
        preserve_ids = _preserve_daikin_pending_ids_for_replan(plan_date)
    with _lock:
        conn = get_connection()
        try:
            if device:
                if preserve_ids:
                    placeholders = ",".join("?" * len(preserve_ids))
                    q = (
                        f"""DELETE FROM action_schedule
                            WHERE date = ? AND device = ? AND status = 'pending'
                            AND id NOT IN ({placeholders})"""
                    )
                    conn.execute(
                        q,
                        (plan_date, device, *sorted(preserve_ids)),
                    )
                else:
                    conn.execute(
                        """DELETE FROM action_schedule
                           WHERE date = ? AND device = ? AND status = 'pending'""",
                        (plan_date, device),
                    )
            else:
                conn.execute(
                    """DELETE FROM action_schedule
                       WHERE date = ? AND status = 'pending'""",
                    (plan_date,),
                )
            conn.commit()
        finally:
            conn.close()


def clear_actions_in_range(
    start_utc_iso: str,
    end_utc_iso: str,
    device: str | None = None,
) -> None:
    """Remove pending actions whose ``start_time`` falls in ``[start, end)``.

    Used by the rolling 24 h planner: a plan written at, e.g., 18:00 today
    straddles today and tomorrow, so clearing by a single ``plan_date`` leaves
    the other date's stale rows in place. Daikin rows inherit the same
    in-flight preservation semantics as :func:`clear_actions_for_date`.
    """
    preserve_ids: set[int] = set()
    if device == "daikin":
        preserve_ids = _preserve_daikin_pending_ids_in_range(start_utc_iso, end_utc_iso)
    with _lock:
        conn = get_connection()
        try:
            if device:
                if preserve_ids:
                    placeholders = ",".join("?" * len(preserve_ids))
                    q = (
                        f"""DELETE FROM action_schedule
                            WHERE device = ? AND status = 'pending'
                            AND start_time >= ? AND start_time < ?
                            AND id NOT IN ({placeholders})"""
                    )
                    conn.execute(
                        q,
                        (device, start_utc_iso, end_utc_iso, *sorted(preserve_ids)),
                    )
                else:
                    conn.execute(
                        """DELETE FROM action_schedule
                           WHERE device = ? AND status = 'pending'
                           AND start_time >= ? AND start_time < ?""",
                        (device, start_utc_iso, end_utc_iso),
                    )
            else:
                conn.execute(
                    """DELETE FROM action_schedule
                       WHERE status = 'pending'
                       AND start_time >= ? AND start_time < ?""",
                    (start_utc_iso, end_utc_iso),
                )
            conn.commit()
        finally:
            conn.close()


def get_active_lwt_offset(now_utc: Any = None, *, max_age_hours: float = 2.0) -> float | None:
    """The LWT offset the device is CURRENTLY on (#866): the ACTIVE daikin ``lwt_preheat`` /
    ``restore`` row (newest start), else the latest ``execution_log.daikin_lwt_offset`` no older
    than ``max_age_hours``, else None (unknown)."""
    from datetime import UTC, datetime, timedelta

    now = now_utc or datetime.now(UTC)
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                """SELECT params FROM action_schedule
                   WHERE device = 'daikin' AND status = 'active'
                   AND action_type IN ('lwt_preheat', 'restore')
                   ORDER BY start_time DESC, id DESC"""
            ).fetchall()
        finally:
            conn.close()
    for r in rows:
        try:
            p = json.loads(r["params"] or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(p, dict) and p.get("lwt_offset") is not None:
            return float(p["lwt_offset"])
    cutoff = (now - timedelta(hours=max_age_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for r in get_execution_logs(from_ts=cutoff, limit=200):
        if r.get("daikin_lwt_offset") is not None:
            return float(r["daikin_lwt_offset"])
    return None


def get_pending_actions_in_range(
    start_utc_iso: str,
    end_utc_iso: str,
    device: str,
    action_types: tuple[str, ...] | None = None,
) -> list[dict[str, Any]]:
    """Pending actions of ``device`` whose ``start_time`` is in ``[start, end)``
    (the exact set :func:`clear_actions_in_range` would delete). #847: lets the
    LWT writer snapshot rows before a clear so it can put them back."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT * FROM action_schedule
                   WHERE device = ? AND status = 'pending'
                   AND start_time >= ? AND start_time < ?
                   ORDER BY start_time, id""",
                (device, start_utc_iso, end_utc_iso),
            )
            rows = [_row_action(r) for r in cur.fetchall()]
        finally:
            conn.close()
    if action_types is not None:
        rows = [r for r in rows if r.get("action_type") in action_types]
    return rows


def schedule_for_date(plan_date: str) -> list[dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT * FROM action_schedule WHERE date = ?
                   ORDER BY device, start_time""",
                (plan_date,),
            )
            return [_row_action(r) for r in cur.fetchall()]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# V2: meteo_forecast
# ---------------------------------------------------------------------------


def save_meteo_forecast_snapshot(
    forecast_fetch_at_utc: str,
    rows: list[dict[str, Any]],
    *,
    source: str = "open-meteo",
    model_name: str | None = None,
    model_version: str | None = None,
    raw_payload_json: str | None = None,
    mark_latest: bool = True,
) -> int:
    """Persist one canonical forecast fetch and its normalized slot rows."""
    if not rows:
        return 0
    n = 0
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT OR IGNORE INTO meteo_forecast_snapshot
                   (forecast_fetch_at_utc, source, model_name, model_version, raw_payload_json)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    str(forecast_fetch_at_utc),
                    str(source),
                    model_name,
                    model_version,
                    raw_payload_json,
                ),
            )
            for r in rows:
                slot = r.get("slot_time")
                if not slot:
                    continue
                conn.execute(
                    """INSERT OR IGNORE INTO meteo_forecast_value
                       (forecast_fetch_at_utc, slot_time, temp_c, solar_w_m2, cloud_cover_pct, direct_pv_kw)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        str(forecast_fetch_at_utc),
                        str(slot),
                        r.get("temp_c"),
                        r.get("solar_w_m2"),
                        r.get("cloud_cover_pct"),
                        r.get("direct_pv_kw"),
                    ),
                )
                n += 1
            if mark_latest:
                conn.execute(
                    """INSERT INTO meteo_forecast_latest_state (id, forecast_fetch_at_utc)
                       VALUES (1, ?)
                       ON CONFLICT(id) DO UPDATE SET forecast_fetch_at_utc=excluded.forecast_fetch_at_utc""",
                    (str(forecast_fetch_at_utc),),
                )
            conn.commit()
        finally:
            conn.close()
    return n


def get_last_good_forecast_snapshots(
    *,
    max_age_hours: float,
    source: str | None = None,
    now_utc: datetime | None = None,
    limit: int = 12,
) -> list[tuple[str, list[dict[str, Any]]]]:
    """#931: recent persisted forecast fetches younger than ``max_age_hours``, newest first.

    ``source`` restricts to one provider label (``"quartz"`` / ``"open-meteo"``)
    so a degraded Open-Meteo fallback snapshot is never mistaken for the
    last-good Quartz one. Each item is ``(forecast_fetch_at_utc, rows)`` (rows
    carry ``slot_time, temp_c, solar_w_m2, cloud_cover_pct, direct_pv_kw``); the
    caller picks the first PLAUSIBLE one. ``now_utc`` is injected so the age
    uses the same clock as the caller.
    """
    now = now_utc or datetime.now(UTC)
    cutoff = (now - timedelta(hours=float(max_age_hours))).isoformat()
    out: list[tuple[str, list[dict[str, Any]]]] = []
    with _lock:
        conn = get_connection()
        try:
            sql = (
                "SELECT forecast_fetch_at_utc FROM meteo_forecast_snapshot "
                "WHERE forecast_fetch_at_utc >= ? AND forecast_fetch_at_utc <= ?"
            )
            args: list[Any] = [cutoff, now.isoformat()]
            if source:
                sql += " AND source = ?"
                args.append(source)
            sql += " ORDER BY forecast_fetch_at_utc DESC LIMIT ?"
            args.append(int(limit))
            for (fetch_at,) in conn.execute(sql, args).fetchall():
                cur = conn.execute(
                    """SELECT slot_time, temp_c, solar_w_m2, cloud_cover_pct, direct_pv_kw
                         FROM meteo_forecast_value
                        WHERE forecast_fetch_at_utc = ?
                        ORDER BY slot_time""",
                    (str(fetch_at),),
                )
                rows = [dict(x) for x in cur.fetchall()]
                if rows:
                    out.append((str(fetch_at), rows))
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()
    return out


def get_latest_pv_source() -> dict[str, Any] | None:
    """#931: ``exogenous_snapshot.pv_source`` of the most recent LP run (status chip)."""
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute(
                "SELECT exogenous_snapshot_json FROM lp_inputs_snapshot "
                "ORDER BY run_id DESC LIMIT 1"
            ).fetchone()
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()
    if not r or not r[0]:
        return None
    try:
        info = json.loads(r[0]).get("pv_source")
    except (ValueError, AttributeError):
        return None
    if not isinstance(info, dict):
        return None
    info.pop("pv_kwh_per_slot", None)  # audit array, not for the status payload
    return info


def _get_latest_meteo_forecast_fetch_at(conn: sqlite3.Connection) -> str | None:
    cur = conn.execute(
        "SELECT forecast_fetch_at_utc FROM meteo_forecast_latest_state WHERE id = 1"
    )
    row = cur.fetchone()
    if row and row[0]:
        return str(row[0])
    cur = conn.execute(
        "SELECT forecast_fetch_at_utc FROM meteo_forecast_snapshot ORDER BY forecast_fetch_at_utc DESC LIMIT 1"
    )
    row = cur.fetchone()
    return str(row[0]) if row and row[0] else None


def _get_latest_meteo_forecast_rows_for_slot_range(
    conn: sqlite3.Connection,
    start_date: str,
    end_date: str,
) -> list[dict[str, Any]]:
    """Latest canonical forecast row per slot for ``start_date <= slot day < end_date``.

    Range predicate on ``slot_time`` (uses ``idx_meteo_forecast_value_slot``);
    ``substr(slot_time, 1, 10) = ?`` defeated the index (0.84 s cold per day).
    ``slot_time`` is ISO text, so ``>= 'YYYY-MM-DD'`` / ``< 'YYYY-MM-DD'`` bounds
    exactly the day(s).
    """
    cur = conn.execute(
        """SELECT substr(mv.slot_time, 1, 10) AS forecast_date,
                  mv.slot_time, mv.temp_c, mv.solar_w_m2, mv.cloud_cover_pct,
                  mv.direct_pv_kw
             FROM meteo_forecast_value mv
             JOIN (
                 SELECT slot_time, MAX(forecast_fetch_at_utc) AS forecast_fetch_at_utc
                   FROM meteo_forecast_value
                  WHERE slot_time >= ? AND slot_time < ?
                  GROUP BY slot_time
             ) latest
               ON latest.slot_time = mv.slot_time
              AND latest.forecast_fetch_at_utc = mv.forecast_fetch_at_utc
            WHERE mv.slot_time >= ? AND mv.slot_time < ?
            ORDER BY mv.slot_time""",
        (start_date, end_date, start_date, end_date),
    )
    return [dict(r) for r in cur.fetchall()]


def _get_latest_meteo_forecast_rows_for_slot_date(
    conn: sqlite3.Connection,
    slot_date: str,
) -> list[dict[str, Any]]:
    """Return the latest canonical forecast row for each slot on *slot_date*.

    Canonical forecast storage keeps one snapshot per fetch plus normalized slot
    rows. For replay and live diagnostics we want the most recent row for each
    slot_time, not just the most recent fetch as a whole.
    """
    nxt = (date.fromisoformat(slot_date) + timedelta(days=1)).isoformat()
    return _get_latest_meteo_forecast_rows_for_slot_range(conn, slot_date, nxt)


def get_meteo_forecast_for_slot_range(start_date: str, end_date: str) -> list[dict[str, Any]]:
    """Latest stored forecast row per slot over ``[start_date, end_date)`` -- one
    query / one lock acquisition (the cockpit's ``/pv/today`` asks for two days)."""
    with _lock:
        conn = get_connection()
        try:
            return _get_latest_meteo_forecast_rows_for_slot_range(conn, start_date, end_date)
        finally:
            conn.close()


def save_meteo_forecast(rows: list[dict[str, Any]], forecast_date: str) -> int:
    """Legacy helper that writes a latest forecast snapshot.

    ``forecast_date`` is retained for compatibility with older callers/tests,
    but canonical production writes should use
    :func:`save_meteo_forecast_snapshot`.
    """
    _ = forecast_date
    return save_meteo_forecast_snapshot(datetime.now(UTC).isoformat(), rows, mark_latest=True)


def get_meteo_forecast(forecast_date: str) -> list[dict[str, Any]]:
    """Return latest forecast rows whose target slot falls on *forecast_date*."""
    with _lock:
        conn = get_connection()
        try:
            rows = _get_latest_meteo_forecast_rows_for_slot_date(conn, forecast_date)
            if rows:
                return rows
            cur = conn.execute(
                "SELECT * FROM meteo_forecast WHERE forecast_date = ? ORDER BY slot_time",
                (forecast_date,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_meteo_forecast_for_slot_date(slot_date: str) -> list[dict[str, Any]]:
    """Return meteo_forecast rows whose slot_time falls on *slot_date*.

    This is distinct from ``forecast_date``: the latter is the solve date used
    when rows were last upserted, while slot_time identifies the actual target
    day the LP/heartbeat needs to reason about.
    """
    with _lock:
        conn = get_connection()
        try:
            rows = _get_latest_meteo_forecast_rows_for_slot_date(conn, slot_date)
            if rows:
                return rows
            cur = conn.execute(
                """SELECT * FROM meteo_forecast
                   WHERE substr(slot_time, 1, 10) = ?
                   ORDER BY slot_time""",
                (slot_date,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_meteo_forecast_at_time(when_utc: str) -> dict[str, Any] | None:
    """Return the forecast row active at *when_utc*.

    Prefers the latest slot at or before ``when_utc``. If the request lands
    before the first available slot, falls back to the earliest future slot so
    bootstrapping still has something to work with.
    """
    with _lock:
        conn = get_connection()
        try:
            latest_fetch_at = _get_latest_meteo_forecast_fetch_at(conn)
            if latest_fetch_at:
                cur = conn.execute(
                    """SELECT substr(slot_time, 1, 10) AS forecast_date,
                              slot_time, temp_c, solar_w_m2, cloud_cover_pct,
                              direct_pv_kw
                       FROM meteo_forecast_value
                       WHERE forecast_fetch_at_utc = ?
                         AND slot_time <= ?
                       ORDER BY slot_time DESC
                       LIMIT 1""",
                    (latest_fetch_at, when_utc),
                )
                row = cur.fetchone()
                if row is not None:
                    return dict(row)
                cur = conn.execute(
                    """SELECT substr(slot_time, 1, 10) AS forecast_date,
                              slot_time, temp_c, solar_w_m2, cloud_cover_pct,
                              direct_pv_kw
                       FROM meteo_forecast_value
                       WHERE forecast_fetch_at_utc = ?
                       ORDER BY slot_time ASC
                       LIMIT 1""",
                    (latest_fetch_at,),
                )
                row = cur.fetchone()
                if row is not None:
                    return dict(row)
            cur = conn.execute(
                """SELECT * FROM meteo_forecast
                   WHERE slot_time <= ?
                   ORDER BY slot_time DESC
                   LIMIT 1""",
                (when_utc,),
            )
            row = cur.fetchone()
            if row is not None:
                return dict(row)
            cur = conn.execute(
                """SELECT * FROM meteo_forecast
                   ORDER BY slot_time ASC
                   LIMIT 1""",
            )
            row = cur.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()



def get_micro_climate_offset_c(lookback: int = 96) -> float:
    """Return mean(actual - forecast) outdoor-temp offset from recent skill rows.

    Preference order:
      1. ``forecast_skill_log`` derived rows, rebuilt from canonical forecast +
         Daikin telemetry.
      2. Legacy ``execution_log`` rows, for bootstrap / backwards compatibility.

    A positive result means the local microclimate runs warmer than forecast;
    negative means colder. Returns 0.0 when no usable rows exist.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """
                SELECT AVG(actual_temp_c - predicted_temp_c)
                FROM (
                    SELECT actual_temp_c, predicted_temp_c
                    FROM forecast_skill_log
                    WHERE actual_temp_c IS NOT NULL
                      AND predicted_temp_c IS NOT NULL
                      AND actual_temp_c != predicted_temp_c
                    ORDER BY built_at_utc DESC, date_utc DESC, hour_of_day DESC
                    LIMIT ?
                )
                """,
                (lookback,),
            )
            row = cur.fetchone()
            val = row[0] if row and row[0] is not None else None
            if val is not None:
                return float(val)

            cur = conn.execute(
                """
                SELECT AVG(daikin_outdoor_temp - forecast_temp_c)
                FROM (
                    SELECT daikin_outdoor_temp, forecast_temp_c
                    FROM execution_log
                    WHERE daikin_outdoor_temp IS NOT NULL
                      AND forecast_temp_c IS NOT NULL
                      AND daikin_outdoor_temp != forecast_temp_c
                    ORDER BY id DESC
                    LIMIT ?
                )
                """,
                (lookback,),
            )
            row = cur.fetchone()
            val = row[0] if row and row[0] is not None else 0.0
            return float(val)
        finally:
            conn.close()


def get_micro_climate_offset_by_hour_c(lookback: int = 96) -> dict[int, float]:
    """Return mean(actual - forecast) offsets grouped by UTC hour-of-day.

    The rows are drawn from ``forecast_skill_log`` because that table already
    represents the canonical forecast-vs-actual comparison. Legacy execution
    logs are intentionally not mixed into the hourly map to avoid duplicating
    the raw source of truth.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """
                SELECT hour_of_day, AVG(actual_temp_c - predicted_temp_c) AS offset_c
                FROM (
                    SELECT hour_of_day, actual_temp_c, predicted_temp_c
                    FROM forecast_skill_log
                    WHERE actual_temp_c IS NOT NULL
                      AND predicted_temp_c IS NOT NULL
                      AND actual_temp_c != predicted_temp_c
                    ORDER BY built_at_utc DESC, date_utc DESC, hour_of_day DESC
                    LIMIT ?
                )
                GROUP BY hour_of_day
                ORDER BY hour_of_day ASC
                """,
                (lookback,),
            )
            out: dict[int, float] = {}
            for row in cur.fetchall():
                hour = row[0]
                offset = row[1]
                if hour is None or offset is None:
                    continue
                out[int(hour)] = float(offset)
            return out
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# V3: Fox ESS daily energy cache
# ---------------------------------------------------------------------------

def compute_fox_energy_daily_from_realtime(
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    max_gap_seconds: int = 1800,
) -> list[dict[str, Any]]:
    """Aggregate ``pv_realtime_history`` instantaneous-power samples into per-day
    kWh totals via trapezoidal integration.

    For each consecutive pair of samples ``(t_a, P_a)`` → ``(t_b, P_b)``, energy
    contribution is ``mean(P_a, P_b) × dt`` where ``dt`` is capped at
    ``max_gap_seconds`` (default 30 min — matches the PV telemetry job's default
    cadence so a normal pair contributes its full interval, while a multi-hour
    heartbeat outage doesn't extrapolate constant power across the gap).

    Daily bucket = UTC date of the *earlier* sample of each pair. Boundary error
    around midnight is bounded by ``max_gap_seconds`` (≤ 10 min × peak power ≈
    < 1 kWh/day worst case at full PV).

    S10.10 (#177) — replaces the broken Fox Cloud per-day API rollup with a
    local computation from telemetry the heartbeat captures every ~3 min.
    Zero Fox quota cost; uses our actual measurements (more accurate than
    Fox Cloud's possibly-rounded summary).

    Returns a list of dicts ready for :func:`upsert_fox_energy_daily`.
    """
    from collections import defaultdict
    from datetime import datetime as _dt

    if start_date is None:
        start_date = (date.today() - timedelta(days=30)).isoformat()
    if end_date is None:
        end_date = date.today().isoformat()

    # Pull samples in the window. Include one sample BEFORE start so the first
    # interval inside the window is integrated correctly.
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT captured_at, solar_power_kw, load_power_kw,
                          grid_import_kw, grid_export_kw,
                          battery_charge_kw, battery_discharge_kw
                   FROM pv_realtime_history
                   WHERE substr(captured_at, 1, 10) BETWEEN ? AND ?
                   ORDER BY captured_at""",
                (start_date, end_date),
            )
            rows_raw = cur.fetchall()
        finally:
            conn.close()

    if len(rows_raw) < 2:
        return []

    # Per-day accumulators, kWh
    METRICS = ("solar", "load", "import", "export", "charge", "discharge")
    COL_BY_METRIC = {
        "solar": 1, "load": 2, "import": 3, "export": 4,
        "charge": 5, "discharge": 6,
    }
    daily: dict[str, dict[str, float]] = defaultdict(lambda: {m: 0.0 for m in METRICS})

    def _parse(ts_raw: str) -> _dt | None:
        try:
            ts = _dt.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
            return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
        except (ValueError, TypeError):
            return None

    prev_ts: _dt | None = None
    prev_vals: list[float] = []
    for row in rows_raw:
        ts = _parse(row[0])
        if ts is None:
            continue
        # Treat None as 0 (interpret missing telemetry as no flow at that instant)
        cur_vals = [float(row[i]) if row[i] is not None else 0.0 for i in range(1, 7)]
        if prev_ts is not None:
            dt_s = min((ts - prev_ts).total_seconds(), max_gap_seconds)
            if dt_s > 0:
                day = prev_ts.date().isoformat()
                bucket = daily[day]
                hours = dt_s / 3600.0
                for m in METRICS:
                    idx = COL_BY_METRIC[m]
                    avg_kw = (prev_vals[idx - 1] + cur_vals[idx - 1]) / 2.0
                    bucket[m] += avg_kw * hours
        prev_ts = ts
        prev_vals = cur_vals

    out: list[dict[str, Any]] = []
    for day in sorted(daily.keys()):
        # Only emit days strictly within the requested range
        if not (start_date <= day <= end_date):
            continue
        b = daily[day]
        out.append({
            "date": day,
            "solar_kwh": round(b["solar"], 3),
            "load_kwh": round(b["load"], 3),
            "import_kwh": round(b["import"], 3),
            "export_kwh": round(b["export"], 3),
            "charge_kwh": round(b["charge"], 3),
            "discharge_kwh": round(b["discharge"], 3),
        })
    return out


def half_hourly_kwh_for_utc_range(
    start_utc: datetime,
    end_utc: datetime,
    column: str,
    *,
    max_gap_seconds: int = 1800,
) -> dict[str, float]:
    """Trapezoidal integration of ``pv_realtime_history.<column>`` over an
    arbitrary UTC range, keyed by ISO half-hour slot start (UTC) — the
    multi-day sibling of :func:`_half_hourly_grid_kwh_for_day` (#818).

    ONE indexed range SEARCH on ``captured_at`` (the per-day helper's
    ``substr(captured_at, 1, 10)`` filter is a whole-index SCAN per call, and
    the table has no retention), bucketed in Python. Pairs are assigned to the
    bucket of the EARLIER sample; only pairs whose earlier sample is inside
    ``[start_utc, end_utc)`` are emitted, so a caller may slice LOCAL days out
    of the result without the UTC-day keying that loses the first local hour
    in BST. Slots with no telemetry get no key.
    """
    from collections import defaultdict
    from datetime import datetime as _dt

    if column not in ("grid_export_kw", "grid_import_kw", "solar_power_kw", "battery_discharge_kw", "battery_charge_kw", "load_power_kw"):
        raise ValueError(f"unsupported column: {column}")
    s_utc = start_utc.astimezone(UTC)
    e_utc = end_utc.astimezone(UTC)
    if e_utc <= s_utc:
        return {}
    # One sample before the start and after the end for boundary integration.
    # Stored forms are ``...Z`` and ``...+00:00``; both sort correctly against a
    # second-precision prefix.
    lo = (s_utc - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    hi = (e_utc + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                f"""SELECT captured_at, {column}
                   FROM pv_realtime_history
                   WHERE captured_at >= ? AND captured_at < ?
                   ORDER BY captured_at""",
                (lo, hi),
            )
            rows_raw = cur.fetchall()
        finally:
            conn.close()
    if len(rows_raw) < 2:
        return {}

    def _parse(ts_raw: str) -> _dt | None:
        try:
            ts = _dt.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
            return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
        except (ValueError, TypeError):
            return None

    buckets: dict[str, float] = defaultdict(float)
    prev_ts: _dt | None = None
    prev_val = 0.0
    for row in rows_raw:
        ts = _parse(row[0])
        if ts is None:
            continue
        cur_val = float(row[1]) if row[1] is not None else 0.0
        if prev_ts is not None:
            dt_s = min((ts - prev_ts).total_seconds(), max_gap_seconds)
            if dt_s > 0 and s_utc <= prev_ts < e_utc:
                slot = prev_ts.astimezone(UTC).replace(
                    minute=(prev_ts.minute // 30) * 30, second=0, microsecond=0
                )
                buckets[slot.isoformat().replace("+00:00", "Z")] += (prev_val + cur_val) / 2.0 * dt_s / 3600.0
        prev_ts = ts
        prev_val = cur_val
    return dict(buckets)


def latest_pv_realtime_sample_utc() -> datetime | None:
    """Timestamp of the newest ``pv_realtime_history`` row (PK lookup), or None."""
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute("SELECT MAX(captured_at) FROM pv_realtime_history").fetchone()
        finally:
            conn.close()
    if not row or not row[0]:
        return None
    try:
        ts = datetime.fromisoformat(str(row[0]).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _half_hourly_grid_kwh_for_day(
    day: date,
    column: str,
    *,
    max_gap_seconds: int = 1800,
) -> dict[str, float]:
    """Shared trapezoidal-integration over ``pv_realtime_history.<column>`` for
    ``day``, keyed by ISO half-hour slot start (UTC). ``column`` must be one of
    ``grid_export_kw`` / ``grid_import_kw`` / ``solar_power_kw`` /
    ``battery_discharge_kw`` / ``load_power_kw`` (caller-vetted).

    Each sample-pair's energy is assigned to the bucket containing the EARLIER
    sample (matching :func:`compute_fox_energy_daily_from_realtime`). The
    ``max_gap_seconds`` cap means a telemetry outage doesn't smear a stale value
    across the gap. Slots with no telemetry get no key — caller decides whether
    to treat missing as zero or fall back to a daily total.
    """
    from collections import defaultdict
    from datetime import datetime as _dt

    if column not in ("grid_export_kw", "grid_import_kw", "solar_power_kw", "battery_discharge_kw", "battery_charge_kw", "load_power_kw"):
        raise ValueError(f"unsupported column: {column}")

    day_iso = day.isoformat()
    # Pull samples for the day plus one before/after for boundary integration.
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                f"""SELECT captured_at, {column}
                   FROM pv_realtime_history
                   WHERE substr(captured_at, 1, 10) BETWEEN ? AND ?
                   ORDER BY captured_at""",
                (
                    (day - timedelta(days=1)).isoformat(),
                    (day + timedelta(days=1)).isoformat(),
                ),
            )
            rows_raw = cur.fetchall()
        finally:
            conn.close()

    if len(rows_raw) < 2:
        return {}

    def _parse(ts_raw: str) -> _dt | None:
        try:
            ts = _dt.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
            return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
        except (ValueError, TypeError):
            return None

    def _slot_key(ts: _dt) -> str:
        # Floor to 30-min boundary (UTC).
        floor_min = (ts.minute // 30) * 30
        slot = ts.replace(minute=floor_min, second=0, microsecond=0)
        return slot.astimezone(UTC).isoformat().replace("+00:00", "Z")

    buckets: dict[str, float] = defaultdict(float)
    prev_ts: _dt | None = None
    prev_val: float = 0.0
    for row in rows_raw:
        ts = _parse(row[0])
        if ts is None:
            continue
        cur_val = float(row[1]) if row[1] is not None else 0.0
        if prev_ts is not None:
            dt_s = min((ts - prev_ts).total_seconds(), max_gap_seconds)
            if dt_s > 0:
                hours = dt_s / 3600.0
                avg_kw = (prev_val + cur_val) / 2.0
                # Only count pairs whose earlier sample falls on `day`.
                if prev_ts.date().isoformat() == day_iso:
                    buckets[_slot_key(prev_ts)] += avg_kw * hours
        prev_ts = ts
        prev_val = cur_val

    return dict(buckets)


def half_hourly_grid_export_kwh_for_day(
    day: date,
    *,
    max_gap_seconds: int = 1800,
) -> dict[str, float]:
    """Per-slot grid-export kWh for ``day``, keyed by ISO half-hour slot start (UTC).

    Trapezoidal integration of ``pv_realtime_history.grid_export_kw``. See
    :func:`_half_hourly_grid_kwh_for_day` for mechanics.

    Used by :mod:`src.analytics.pnl` to value realised exports against per-slot
    Octopus Outgoing rates (issue #207).
    """
    return _half_hourly_grid_kwh_for_day(day, "grid_export_kw", max_gap_seconds=max_gap_seconds)


def half_hourly_solar_kwh_for_day(
    day: date,
    *,
    max_gap_seconds: int = 1800,
) -> dict[str, float]:
    """Per-slot realised solar (PV generation) kWh for ``day``, keyed by ISO
    half-hour slot start (UTC).

    Trapezoidal integration of ``pv_realtime_history.solar_power_kw``. See
    :func:`_half_hourly_grid_kwh_for_day` for mechanics. Powers the
    ``GET /api/v1/pv/today`` planned-vs-realised overlay.
    """
    return _half_hourly_grid_kwh_for_day(day, "solar_power_kw", max_gap_seconds=max_gap_seconds)


def half_hourly_grid_import_kwh_for_day(
    day: date,
    *,
    max_gap_seconds: int = 1800,
) -> dict[str, float]:
    """Per-slot grid-import kWh for ``day``, keyed by ISO half-hour slot start (UTC).

    Trapezoidal integration of ``pv_realtime_history.grid_import_kw``. Used by
    :mod:`src.analytics.pnl` to compute the *real* net cost — billing
    measured grid import (not household load) at per-slot Agile rates.

    Issue #306: prior to this helper, ``compute_daily_pnl`` multiplied
    ``execution_log.consumption_kwh`` (= load × Agile) which inflated absolute
    £ figures ~3-4× because PV + battery self-supply was treated as if grid-
    bought. The V13 nightly Octopus backfill was supposed to overwrite the
    estimated rows with metered import but had been failing silently for
    weeks (Octopus deprecated ``order_by=asc``).
    """
    return _half_hourly_grid_kwh_for_day(day, "grid_import_kw", max_gap_seconds=max_gap_seconds)


def half_hourly_battery_discharge_kwh_for_day(
    day: date,
    *,
    max_gap_seconds: int = 1800,
) -> dict[str, float]:
    """Per-slot battery-DISCHARGE kWh for ``day`` (UTC half-hour slots).

    Trapezoidal integration of ``pv_realtime_history.battery_discharge_kw`` —
    how much the battery contributed to covering load each slot. Used by the
    Consumption "by source" view (solar self-use + battery + grid = load).
    """
    return _half_hourly_grid_kwh_for_day(day, "battery_discharge_kw", max_gap_seconds=max_gap_seconds)


def upsert_fox_energy_daily(rows: list[dict[str, Any]]) -> int:
    """Upsert Fox daily energy rows (dicts with date, solar_kwh, load_kwh, …).

    Returns number of rows inserted/updated.
    """
    if not rows:
        return 0
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            n = 0
            for r in rows:
                conn.execute(
                    """INSERT INTO fox_energy_daily
                       (date, solar_kwh, load_kwh, import_kwh, export_kwh,
                        charge_kwh, discharge_kwh, fetched_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(date) DO UPDATE SET
                         solar_kwh=excluded.solar_kwh,
                         load_kwh=excluded.load_kwh,
                         import_kwh=excluded.import_kwh,
                         export_kwh=excluded.export_kwh,
                         charge_kwh=excluded.charge_kwh,
                         discharge_kwh=excluded.discharge_kwh,
                         fetched_at=excluded.fetched_at""",
                    (
                        r.get("date"),
                        r.get("solar_kwh"),
                        r.get("load_kwh"),
                        r.get("import_kwh"),
                        r.get("export_kwh"),
                        r.get("charge_kwh"),
                        r.get("discharge_kwh"),
                        now,
                    ),
                )
                n += 1
            conn.commit()
            return n
        finally:
            conn.close()


def get_fox_energy_daily(limit: int = 90) -> list[dict[str, Any]]:
    """Return recent fox_energy_daily rows (newest first)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM fox_energy_daily ORDER BY date DESC LIMIT ?", (limit,)
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def upsert_daikin_consumption_daily(
    *,
    date: str,
    kwh_total: float | None,
    kwh_heating: float | None = None,
    kwh_dhw: float | None = None,
    cop_daily: float | None = None,
    source: str = "unknown",
) -> None:
    """Upsert one ``daikin_consumption_daily`` row. Idempotent.

    ``source`` is the provenance flag: ``onecta`` | ``telemetry_integral`` |
    ``unknown``. Lets the cockpit show "from cloud" vs "estimated locally".

    NULL never clobbers a known split: ``sync_daikin_daily`` (the on-demand
    insights path) upserts with ``kwh_dhw=None``/``cop_daily=None``, which
    used to overwrite the nightly rollup's real heating/DHW split — silently
    starving the DHW forecast auto-scale (#534) of its input. COALESCE keeps
    the best-known value per column.
    """
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO daikin_consumption_daily
                   (date, kwh_total, kwh_heating, kwh_dhw, cop_daily, source, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(date) DO UPDATE SET
                     kwh_total=COALESCE(excluded.kwh_total, kwh_total),
                     kwh_heating=COALESCE(excluded.kwh_heating, kwh_heating),
                     kwh_dhw=COALESCE(excluded.kwh_dhw, kwh_dhw),
                     cop_daily=COALESCE(excluded.cop_daily, cop_daily),
                     source=excluded.source,
                     fetched_at=excluded.fetched_at""",
                (date, kwh_total, kwh_heating, kwh_dhw, cop_daily, source, now),
            )
            conn.commit()
        finally:
            conn.close()


def upsert_daikin_consumption_2hourly(
    *,
    date: str,
    bucket_idx: int,
    kwh_total: float | None,
    kwh_heating: float | None = None,
    kwh_dhw: float | None = None,
    source: str = "onecta",
) -> None:
    """Upsert one ``daikin_consumption_2hourly`` row (#238). Idempotent.

    Re-polling the same day overwrites the previous row, which is the
    correct semantics: future buckets arrive as later polls fetch the
    payload, and earlier-bucket values can also revise as Onecta's
    aggregator settles.
    """
    if not (0 <= int(bucket_idx) <= 11):
        raise ValueError(f"bucket_idx must be in [0, 11], got {bucket_idx}")
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO daikin_consumption_2hourly
                   (date, bucket_idx, kwh_total, kwh_heating, kwh_dhw, source, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(date, bucket_idx) DO UPDATE SET
                     kwh_total=excluded.kwh_total,
                     kwh_heating=excluded.kwh_heating,
                     kwh_dhw=excluded.kwh_dhw,
                     source=excluded.source,
                     fetched_at=excluded.fetched_at""",
                (date, int(bucket_idx), kwh_total, kwh_heating, kwh_dhw, source, now),
            )
            conn.commit()
        finally:
            conn.close()


def get_nonzero_lwt_offset_windows(
    start_date: str, end_date: str, *, positive_only: bool = False,
) -> list[tuple[str, str]]:
    """``(start_time, end_time)`` UTC-ISO pairs of every ``lwt_preheat`` action
    with a non-zero offset whose plan ``date`` falls in the inclusive range.

    Used to EXCLUDE HEM-commanded offset windows from measured-heating
    signals (#540): both the k_per_degc regression and the pre-heat demand
    gate must observe the firmware's NATURAL behaviour, not HEM's own echo —
    the June-2026 incident showed offsets waking the compressor and the
    calibration then learning from the heating they caused.

    Status filter covers the REAL lifecycle (pending → active →
    completed/failed; review H1 on #541 — 'in_flight' is never stored):
    'active' matters most, because a multi-hour window is live exactly when
    overlapping re-plans evaluate the gate. 'failed' is included
    conservatively (may have half-applied). 'pending' never fired → clean.

    The plan ``date`` left edge is padded by one day (review H2): a rolling
    plan written in the evening carries windows that SPILL past midnight
    under the previous plan_date; filtering strictly by date made those
    windows invisible to a lookback starting the next day, re-counting their
    heating as natural demand (every-other-day gate oscillation). The pad
    only over-fetches — actual exclusion is keyed off start/end timestamps.

    ``positive_only`` (#847): keep only windows with ``lwt_offset > 0`` (boosts).
    A coast/setback cannot wake the compressor, so its buckets are clean
    evidence of natural demand (an under-estimate — the conservative direction).
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT start_time, end_time, params FROM action_schedule
                   WHERE device = 'daikin' AND action_type = 'lwt_preheat'
                     AND date >= date(?, '-1 day') AND date <= ?
                     AND status IN ('completed', 'active', 'failed')""",
                (start_date, end_date),
            )
            out: list[tuple[str, str]] = []
            for r in cur.fetchall():
                try:
                    off = json.loads(r["params"] or "{}").get("lwt_offset", 0)
                except (json.JSONDecodeError, TypeError):
                    off = 1  # unparseable → treat as contaminated (conservative)
                if positive_only:
                    try:
                        keep = float(off) > 0
                    except (TypeError, ValueError):
                        keep = True  # unparseable → contaminated (conservative)
                else:
                    keep = bool(off)
                if keep:
                    out.append((str(r["start_time"]), str(r["end_time"])))
            return out
        finally:
            conn.close()


def get_dhw_boost_windows(start_date: str, end_date: str) -> list[tuple[str, str]]:
    """``(start_time, end_time)`` UTC-ISO pairs of tank windows whose measured
    DHW energy is NOT the ordinary schedule's doing, for dhw_bucket_bias
    decontamination:

    * every ``tank_negative_boost`` action — deliberate max-heating the
      forecast budgets separately (the boost ramp in dhw_policy). ``skipped``
      is included: a skipped boost leaves boost-sized COMMITTED forecast
      against ordinary actuals, poisoning the ratio the other way.
    * every ``tank_user_boost`` ("Banho extra hoje", #901) in any terminal
      status: the finished row no longer carries the override flag, yet the
      Powerful/hot-tank energy it caused is not the ordinary schedule's.
    * any tank action a user manually overrode (``overridden_by_user_at``) —
      hand-set tank state produces energy the schedule never predicted.

    Same date-pad rationale as :func:`get_nonzero_lwt_offset_windows`.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT start_time, end_time FROM action_schedule
                   WHERE device = 'daikin'
                     AND date >= date(?, '-1 day') AND date <= ?
                     AND (
                       (action_type = 'tank_negative_boost'
                        AND status IN ('completed', 'active', 'failed', 'skipped'))
                       OR (action_type = 'tank_user_boost'
                           AND status IN ('completed', 'active', 'failed', 'skipped'))
                       OR (action_type LIKE 'tank_%'
                           AND overridden_by_user_at IS NOT NULL)
                     )""",
                (start_date, end_date),
            )
            return [(str(r["start_time"]), str(r["end_time"])) for r in cur.fetchall()]
        finally:
            conn.close()


def measured_space_heating_kwh_excluding_offset_windows(
    lookback_hours: int = 48,
    *,
    rows_filter: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    positive_only: bool = True,
    diag: dict[str, Any] | None = None,
) -> float:
    """Trailing measured space-heating kWh from ``daikin_consumption_2hourly``,
    EXCLUDING 2-hour buckets overlapped by a HEM ``lwt_preheat`` BOOST window.

    #847: only POSITIVE-offset windows contaminate (``positive_only=True``);
    coasts/setbacks cannot induce heating, and excluding them made a
    ``DAIKIN_LWT_SOURCE=lp`` plan (offsets over most of the horizon) close the
    gate on itself. ``diag`` (optional dict) receives ``excluded_buckets``.

    Powers the pre-heat demand gate (#540): without the exclusion the gate
    would feed on offset-induced heating and hold itself open forever. With
    it, June converges shut within a day or two of residual decay, while a
    real winter day still shows natural heating in the non-offset buckets.
    Bucket grid is local-date × 2 h (bucket_idx 0-11, hour//2).
    """
    tz = ZoneInfo(getattr(config, "BULLETPROOF_TIMEZONE", "Europe/London"))
    now_local = datetime.now(tz)
    start_local = now_local - timedelta(hours=lookback_hours)
    start_date = start_local.date().isoformat()
    end_date = now_local.date().isoformat()

    rows = get_daikin_consumption_2hourly_range(start_date, end_date)
    if not rows:
        # No 2-hourly split cached. The daily totals CANNOT be decontaminated
        # (no intra-day resolution), so falling back to them while offset
        # windows exist would count HEM-induced heating as natural demand and
        # latch the gate open exactly when its primary signal is broken
        # (review M1 on #541) — return 0 (gate-closed direction) instead.
        # With no offsets in range, the daily totals are clean and usable.
        if get_nonzero_lwt_offset_windows(start_date, end_date, positive_only=positive_only):
            logger.warning(
                "measured_space_heating: 2-hourly split missing %s..%s while "
                "offset windows exist — cannot decontaminate daily totals; "
                "returning 0 (demand-gate-closed direction)",
                start_date, end_date,
            )
            return 0.0
        logger.warning(
            "measured_space_heating: 2-hourly split missing %s..%s — falling "
            "back to whole-day daily totals (coarser than the %dh lookback)",
            start_date, end_date, lookback_hours,
        )
        daily = get_daikin_consumption_daily_range(start_date, end_date)
        return float(sum(r.get("kwh_heating") or 0.0 for r in daily))

    if rows_filter is not None:
        # #749/#807: let the caller ZERO phantom single-quantum onecta_cache
        # buckets (the #760 learner guard) before the sum — the gate used to
        # count them as demand and arm summer boosts off counter blips. Applied
        # AFTER the empty-check above so a filter can never flip the gate onto
        # the unfiltered daily totals.
        rows = rows_filter(rows) or rows
    # Thermal-lag tail: HEM-induced heat bleeds into the 2-h bucket(s) AFTER an
    # offset window closes (the live June self-loop counted those as natural
    # demand and latched the gate open). Exclude this many trailing buckets too.
    tail_buckets = max(0, int(getattr(config, "DAIKIN_LWT_PREHEAT_DECONTAM_TAIL_BUCKETS", 1)))
    excluded: set[tuple[str, int]] = set()
    for s_iso, e_iso in get_nonzero_lwt_offset_windows(start_date, end_date, positive_only=positive_only):
        try:
            s = datetime.fromisoformat(s_iso.replace("Z", "+00:00")).astimezone(tz)
            e = datetime.fromisoformat(e_iso.replace("Z", "+00:00")).astimezone(tz)
        except (ValueError, TypeError):
            continue
        e_padded = e + timedelta(hours=2 * tail_buckets)
        cur = s.replace(minute=0, second=0, microsecond=0)
        cur = cur.replace(hour=(cur.hour // 2) * 2)
        while cur < e_padded:
            excluded.add((cur.date().isoformat(), cur.hour // 2))
            cur += timedelta(hours=2)
    if diag is not None:
        diag["excluded_buckets"] = len(excluded)

    total = 0.0
    for r in rows:
        # Only buckets inside the trailing window count.
        bucket_start = datetime.combine(
            date.fromisoformat(str(r["date"])),
            datetime.min.time(),
            tzinfo=tz,
        ) + timedelta(hours=2 * int(r["bucket_idx"]))
        if bucket_start < start_local or bucket_start >= now_local:
            continue
        if (str(r["date"]), int(r["bucket_idx"])) in excluded:
            continue
        total += float(r.get("kwh_heating") or 0.0)
    return total


def get_daikin_consumption_2hourly_range(
    start_date: str, end_date: str
) -> list[dict[str, Any]]:
    """All 2-hourly Daikin consumption rows in ``[start_date, end_date]`` inclusive,
    ordered by (date ASC, bucket_idx ASC)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM daikin_consumption_2hourly "
                "WHERE date >= ? AND date <= ? "
                "ORDER BY date ASC, bucket_idx ASC",
                (start_date, end_date),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_daikin_consumption_daily_by_date(date_str: str) -> dict[str, Any] | None:
    """Single-day Daikin consumption row, or None if not cached."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM daikin_consumption_daily WHERE date = ?", (date_str,)
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def get_daikin_consumption_daily_range(start_date: str, end_date: str) -> list[dict[str, Any]]:
    """All Daikin consumption rows in ``[start_date, end_date]`` inclusive, ASC."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM daikin_consumption_daily "
                "WHERE date >= ? AND date <= ? ORDER BY date ASC",
                (start_date, end_date),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_fox_energy_daily_by_date(date_str: str) -> dict[str, Any] | None:
    """Single-day Fox energy row, or None when not cached.

    ``date_str`` is ISO ``YYYY-MM-DD``. Returned dict carries ``fetched_at``
    so callers can decide if a refresh is warranted.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM fox_energy_daily WHERE date = ?", (date_str,)
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def get_fox_energy_daily_range(start_date: str, end_date: str) -> list[dict[str, Any]]:
    """All Fox energy rows within ``[start_date, end_date]`` inclusive, ordered ASC.

    Both bounds are ISO ``YYYY-MM-DD`` strings; SQLite compares them as text
    which works because the column is normalised that way.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM fox_energy_daily WHERE date >= ? AND date <= ? "
                "ORDER BY date ASC",
                (start_date, end_date),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def upsert_octopus_daily_meter(
    date_str: str,
    *,
    import_kwh: float | None,
    export_kwh: float | None,
    slots_fetched: int | None = None,
    slots_expected: int | None = None,
) -> None:
    """Cache Octopus smart-meter daily totals (one row per local date).

    Both kWh args are nullable — export is None for households without an
    Outgoing tariff. ``fetched_at`` is set to UTC now on every call so
    callers can detect stale rows.

    ``slots_fetched`` / ``slots_expected`` (#795) record how complete the
    fetch was, so ``get_octopus_meter_last_day`` can ask "was this day
    published?" instead of inferring it from the energy total — which
    discards genuinely low-import days. Omit them and the row reads as
    legacy (NULL), keeping the old energy-based reading.
    """
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO octopus_daily_meter
                   (date, import_kwh, export_kwh, fetched_at,
                    slots_fetched, slots_expected)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(date) DO UPDATE SET
                     import_kwh = excluded.import_kwh,
                     export_kwh = excluded.export_kwh,
                     fetched_at = excluded.fetched_at,
                     slots_fetched = excluded.slots_fetched,
                     slots_expected = excluded.slots_expected""",
                (date_str, import_kwh, export_kwh, now,
                 slots_fetched, slots_expected),
            )
            conn.commit()
        finally:
            conn.close()


def get_octopus_daily_meter(date_str: str) -> dict[str, Any] | None:
    """Cached Octopus smart-meter daily totals for ``date_str`` or None.

    Returns ``{"date", "import_kwh", "export_kwh", "fetched_at"}``. The brief
    surfaces this side-by-side with ``fox_energy_daily`` for divergence audit.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM octopus_daily_meter WHERE date = ?", (date_str,)
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


#: #795 — a day counts as published when this fraction of its half-hour slots
#: came back. Mirrors ``consumption_backfill.PUBLISHED_COVERAGE_MIN``.
METER_PUBLISHED_COVERAGE_MIN = 0.9

#: Legacy plausibility floor, applied ONLY to pre-migration rows that carry no
#: coverage stamp. Kept so the known garbage rows (2026-05-09..20) stay
#: excluded; never applied to rows written after #795.
METER_LEGACY_PLAUSIBLE_IMPORT_KWH = 0.5


def get_octopus_meter_last_day() -> str | None:
    """Most recent local date with a PUBLISHED cached Octopus daily-meter row.

    Drives the brief's meter-staleness warning (#533): when this lags today by
    more than ``CONSUMPTION_METER_STALE_DAYS`` the PnL has silently been
    running on Fox CT-clamp data alone. So the filter has to exclude days
    Octopus had not published yet — during a meter outage Octopus yields
    NULL-import rows (empty fetch) or near-zero garbage, and counting those
    would advance MAX(date) daily and mute the alarm in exactly the failure
    mode it exists for.

    #795: that used to be judged by energy (``import_kwh >= 0.5``), on the
    premise that a real household never uses less than ~0.5 kWh/day. False for
    a solar house with a battery and nobody home — prod imported 0.257-0.354
    kWh/day on 2026-08-19..21 (Fox independently agreed), so three complete,
    real days were discarded and the cockpit read "meter stale, 5 days".

    Coverage is the honest discriminator: an unpublished day comes back with
    few or no slots, a published one comes back complete however little energy
    flowed. Rows written since #795 carry that stamp; older rows have no stamp
    and fall back to the legacy energy floor.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT MAX(date) AS d FROM octopus_daily_meter
                   WHERE (
                       slots_expected IS NOT NULL AND slots_expected > 0
                       AND slots_fetched IS NOT NULL
                       AND (CAST(slots_fetched AS REAL) / slots_expected) >= ?
                       AND import_kwh IS NOT NULL AND import_kwh > 0
                   ) OR (
                       slots_expected IS NULL AND import_kwh >= ?
                   )""",
                (METER_PUBLISHED_COVERAGE_MIN, METER_LEGACY_PLAUSIBLE_IMPORT_KWH),
            )
            r = cur.fetchone()
            return r["d"] if r and r["d"] else None
        finally:
            conn.close()


def count_metered_execution_slots(start_utc_iso: str, end_utc_iso: str) -> int:
    """Count ``execution_log`` rows already rewritten to metered truth in
    ``[start, end)``. Includes ``metered_synthetic`` (issue #199 fallback
    rows) — both mean Octopus data landed for the slot. Used by the backfill
    sweep (#533) to decide whether a past day still needs a re-attempt.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT COUNT(*) AS n FROM execution_log
                   WHERE timestamp >= ? AND timestamp < ?
                     AND source LIKE 'metered%'""",
                (start_utc_iso, end_utc_iso),
            )
            return int(cur.fetchone()["n"])
        finally:
            conn.close()


def get_fox_energy_dates_for_month(year: int, month: int) -> set[str]:
    """Set of ``YYYY-MM-DD`` already cached for the given calendar month.

    Used by the read-through Fox cache to compute the missing days that
    actually need a cloud fetch.
    """
    prefix = f"{year:04d}-{month:02d}-"
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT date FROM fox_energy_daily WHERE date LIKE ?",
                (f"{prefix}%",),
            )
            return {r["date"] for r in cur.fetchall()}
        finally:
            conn.close()


def save_indoor_readings(readings: list[dict[str, Any]]) -> int:
    """Batch-insert indoor temperature readings (#540 W1). Each dict:
    ``{captured_at, temp_c, room?, source?, quality?}``. Idempotent on
    (captured_at, room) so re-pushes don't double-count. Returns rows written.

    ``captured_at`` is normalised to canonical UTC Z form so a getter keyed on
    ISO string ordering is correct regardless of the pusher's offset format.
    """
    written = 0
    with _lock:
        conn = get_connection()
        try:
            for r in readings:
                ts = _parse_iso_utc(r.get("captured_at"))
                temp = r.get("temp_c")
                if ts is None or temp is None:
                    continue
                key = ts.strftime("%Y-%m-%dT%H:%M:%SZ")
                cur = conn.execute(
                    """INSERT OR IGNORE INTO room_temperature_history
                       (captured_at, room, temp_c, source, quality)
                       VALUES (?, ?, ?, ?, ?)""",
                    (key, str(r.get("room") or "home"), float(temp),
                     r.get("source"), r.get("quality")),
                )
                written += cur.rowcount
            conn.commit()
        finally:
            conn.close()
    return written


def get_soc_pct_at(ts_utc: datetime, max_gap_minutes: int = 20) -> float | None:
    """Battery SoC (%) of the ``pv_realtime_history`` sample nearest to
    ``ts_utc`` within ±``max_gap_minutes``, else None (#831)."""
    # Stored forms are both ``...Z`` and ``...+00:00``: pad the SQL range by 1 s
    # (they differ at that character) and apply the exact gap in Python.
    pad = timedelta(seconds=1)
    lo = (ts_utc - timedelta(minutes=max_gap_minutes) - pad).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    hi = (ts_utc + timedelta(minutes=max_gap_minutes) + pad).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT captured_at, soc_pct FROM pv_realtime_history "
                "WHERE soc_pct IS NOT NULL AND captured_at >= ? AND captured_at <= ?",
                (lo, hi),
            ).fetchall()
        finally:
            conn.close()
    best: tuple[float, float] | None = None
    for r in rows:
        t = _parse_iso_utc(r["captured_at"])
        if t is None:
            continue
        gap = abs((t - ts_utc).total_seconds())
        if gap > max_gap_minutes * 60:
            continue
        if best is None or gap < best[0]:
            best = (gap, float(r["soc_pct"]))
    return None if best is None else best[1]


def get_latest_lp_inputs_for_plan_date(plan_date: str) -> dict[str, Any] | None:
    """Newest ``lp_inputs_snapshot`` row anchored on ``plan_date`` (#831)."""
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute(
                "SELECT * FROM lp_inputs_snapshot WHERE plan_date = ? ORDER BY run_id DESC LIMIT 1",
                (plan_date,),
            ).fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


# ── #838: LWT learning log ────────────────────────────────────────────────

_LWT_PLANNED_COLS = (
    "run_id", "plan_updated_at_utc", "ceiling_c", "gain_kw", "source", "coast_mode", "offset_lp_raw", "offset_written",
    "indoor_pred_c", "floor_c", "margin_c", "outdoor_fc_c", "e_space_kwh",
    "cop_space", "price_band", "curve_lwt_c", "coast_target_lwt_c", "coast_delta_c",
)
_LWT_REALISED_COLS = (
    "indoor_real_c", "indoor_rooms_json", "indoor_min_c", "outdoor_real_c",
    "lwt_actual_c", "device_offset", "heating_kwh", "heating_kwh_source", "pv_real_kw",
)


def upsert_lwt_learning_planned(rows: list[dict[str, Any]]) -> int:
    """Upsert the PLANNED fields per slot (latest plan wins). Keeps the first
    ``written_at_utc`` and never touches realised fields; slots already filled
    by the nightly job (``filled_at_utc`` set) are left untouched."""
    if not rows:
        return 0
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    cols = ", ".join(_LWT_PLANNED_COLS)
    ph = ", ".join(f":{c}" for c in _LWT_PLANNED_COLS)
    upd = ", ".join(f"{c}=excluded.{c}" for c in _LWT_PLANNED_COLS)
    n = 0
    with _lock:
        conn = get_connection()
        try:
            for r in rows:
                d = {c: r.get(c) for c in _LWT_PLANNED_COLS}
                d["slot_time_utc"] = r["slot_time_utc"]
                d["written_at_utc"] = now_iso
                d["plan_updated_at_utc"] = r.get("plan_updated_at_utc") or now_iso
                conn.execute(
                    f"""INSERT INTO lwt_learning_log (slot_time_utc, written_at_utc, {cols})
                        VALUES (:slot_time_utc, :written_at_utc, {ph})
                        ON CONFLICT(slot_time_utc) DO UPDATE SET {upd}
                        WHERE lwt_learning_log.filled_at_utc IS NULL""",
                    d,
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def stamp_lwt_learning_run_id(plan_token: str, run_id: int) -> int:
    """Set ``run_id`` on the planned rows written by the plan carrying ``plan_token``
    (``plan_updated_at_utc``) — the optimizer log row only exists AFTER dispatch."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "UPDATE lwt_learning_log SET run_id=? WHERE plan_updated_at_utc=? AND filled_at_utc IS NULL",
                (int(run_id), str(plan_token)),
            )
            conn.commit()
            return int(cur.rowcount or 0)
        finally:
            conn.close()


def update_lwt_learning_realised(slot_time_utc: str, fields: dict[str, Any]) -> bool:
    """Fill the realised fields of an existing slot row (creates a bare row when
    the slot was never planned, so the estimator still sees the measurements)."""
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    d = {c: fields.get(c) for c in _LWT_REALISED_COLS}
    d["slot_time_utc"] = slot_time_utc
    d["filled_at_utc"] = now_iso
    sets = ", ".join(f"{c}=:{c}" for c in _LWT_REALISED_COLS)
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO lwt_learning_log (slot_time_utc) VALUES (?)",
                (slot_time_utc,),
            )
            cur = conn.execute(
                f"UPDATE lwt_learning_log SET {sets}, filled_at_utc=:filled_at_utc "
                "WHERE slot_time_utc=:slot_time_utc",
                d,
            )
            conn.commit()
            return bool(cur.rowcount)
        finally:
            conn.close()


def get_lwt_learning_rows(start_utc_iso: str, end_utc_iso: str) -> list[dict[str, Any]]:
    """Slots in ``[start, end)`` (Z-form ISO), oldest first."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM lwt_learning_log WHERE slot_time_utc >= ? AND slot_time_utc < ? "
                "ORDER BY slot_time_utc",
                (start_utc_iso, end_utc_iso),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def upsert_lwt_learning_daily(row: dict[str, Any]) -> None:
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO lwt_learning_daily
                     (date, n_coast_slots, n_heat_slots, ua_est_w_per_k, k_est_kw_per_c,
                      pred_err_mean_c, pred_err_p90_c, payload_json, built_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(date) DO UPDATE SET
                     n_coast_slots=excluded.n_coast_slots, n_heat_slots=excluded.n_heat_slots,
                     ua_est_w_per_k=excluded.ua_est_w_per_k, k_est_kw_per_c=excluded.k_est_kw_per_c,
                     pred_err_mean_c=excluded.pred_err_mean_c, pred_err_p90_c=excluded.pred_err_p90_c,
                     payload_json=excluded.payload_json, built_at_utc=excluded.built_at_utc""",
                (
                    row["date"], row.get("n_coast_slots"), row.get("n_heat_slots"),
                    row.get("ua_est_w_per_k"), row.get("k_est_kw_per_c"),
                    row.get("pred_err_mean_c"), row.get("pred_err_p90_c"),
                    json.dumps(row.get("payload") or {}, default=str),
                    datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def get_lwt_learning_daily(limit: int = 14) -> list[dict[str, Any]]:
    """Newest-first daily summaries (payload parsed)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM lwt_learning_daily ORDER BY date DESC LIMIT ?", (int(limit),)
            )
            out = []
            for r in cur.fetchall():
                d = dict(r)
                try:
                    d["payload"] = json.loads(d.pop("payload_json") or "{}")
                except (TypeError, ValueError):
                    d["payload"] = {}
                out.append(d)
            return out
        finally:
            conn.close()



def upsert_cosy_scorecard(row: dict[str, Any]) -> None:
    """Idempotent write of one scored day (#831)."""
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO cosy_scorecard_daily
                     (date, score, peak_import_kwh, import_kwh, import_cost_gbp, avg_import_p,
                      ideal_avg_import_p, net_cost_gbp, payload_json, built_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(date) DO UPDATE SET
                     score=excluded.score, peak_import_kwh=excluded.peak_import_kwh,
                     import_kwh=excluded.import_kwh, import_cost_gbp=excluded.import_cost_gbp,
                     avg_import_p=excluded.avg_import_p, ideal_avg_import_p=excluded.ideal_avg_import_p,
                     net_cost_gbp=excluded.net_cost_gbp, payload_json=excluded.payload_json,
                     built_at_utc=excluded.built_at_utc""",
                (
                    row["date"], row.get("score"), row.get("peak_import_kwh"), row.get("import_kwh"),
                    row.get("import_cost_gbp"), row.get("avg_import_p"), row.get("ideal_avg_import_p"),
                    row.get("net_cost_gbp"), json.dumps(row.get("payload") or {}, default=str),
                    row.get("built_at_utc") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def get_cosy_scorecards(limit: int = 14, *, up_to: str | None = None) -> list[dict[str, Any]]:
    """Newest-first scorecard rows (payload parsed), optionally ``date <= up_to``."""
    with _lock:
        conn = get_connection()
        try:
            if up_to:
                cur = conn.execute(
                    "SELECT * FROM cosy_scorecard_daily WHERE date <= ? ORDER BY date DESC LIMIT ?",
                    (up_to, int(limit)),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM cosy_scorecard_daily ORDER BY date DESC LIMIT ?", (int(limit),)
                )
            out = []
            for r in cur.fetchall():
                d = dict(r)
                try:
                    d["payload"] = json.loads(d.pop("payload_json") or "{}")
                except (TypeError, ValueError):
                    d["payload"] = {}
                out.append(d)
            return out
        finally:
            conn.close()


def get_latest_soc_pct() -> float | None:
    """Newest non-null battery SoC (%) in ``pv_realtime_history`` (#821)."""
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute(
                "SELECT soc_pct FROM pv_realtime_history WHERE soc_pct IS NOT NULL "
                "ORDER BY captured_at DESC LIMIT 1"
            ).fetchone()
        finally:
            conn.close()
    return None if r is None else float(r["soc_pct"])


def get_latest_indoor_reading(max_age_minutes: int = 30) -> dict[str, Any] | None:
    """Freshest house indoor temperature (#540 W1), or None when no reading is
    within ``max_age_minutes`` (→ caller falls back to the estimator).

    Multi-room aware: returns the MEAN of the latest reading per room (within the
    staleness window), plus the newest ``captured_at`` and the room list, so the
    comfort guard / LP get one representative house temperature."""
    cutoff = (datetime.now(UTC) - timedelta(minutes=max_age_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT room, temp_c, captured_at FROM room_temperature_history r
                   WHERE captured_at >= ?
                     AND captured_at = (
                       SELECT MAX(captured_at) FROM room_temperature_history
                       WHERE room = r.room AND captured_at >= ?)""",
                (cutoff, cutoff),
            )
            rows = cur.fetchall()
        finally:
            conn.close()
    if not rows:
        return None
    temps = [float(r["temp_c"]) for r in rows]
    rooms_c = {str(r["room"]): round(float(r["temp_c"]), 2) for r in rows}
    agg_mode, temp = aggregate_indoor_c(rooms_c)
    return {
        "temp_c": round(temp, 2),
        "captured_at": max(str(r["captured_at"]) for r in rows),
        "rooms": sorted({str(r["room"]) for r in rows}),
        "n_rooms": len(rows),
        # #820 — the per-room picture behind the single number.
        "rooms_c": rooms_c,
        "mean_c": round(sum(temps) / len(temps), 2),
        "spread_c": round(max(temps) - min(temps), 2),
        "aggregate": agg_mode,
    }


_WARNED_MISSING_ROOMS: set[str] = set()


def aggregate_indoor_c(rooms_c: dict[str, float]) -> tuple[str, float]:
    """#820 — collapse the fresh per-room readings into THE house temperature
    per ``INDOOR_COMFORT_AGGREGATE`` (runtime setting): ``mean`` (default),
    ``min`` (the coldest room sets comfort — a cold kitchen is no longer hidden
    by a warm corridor), ``max``, or ``room:<name>`` (that room, case-insensitive;
    falls back to the mean when it is not among the fresh rooms). Returns
    ``(mode_applied, temp_c)`` so the caller can report what was used."""
    from .config import config

    vals = [float(v) for v in rooms_c.values()]
    if not vals:
        raise ValueError("no rooms")
    mean = sum(vals) / len(vals)
    try:
        mode = str(getattr(config, "INDOOR_COMFORT_AGGREGATE", "mean") or "mean").strip().lower()
    except Exception:
        mode = "mean"
    if mode == "min":
        return "min", min(vals)
    if mode == "max":
        return "max", max(vals)
    if mode.startswith("room:"):
        want = mode.split(":", 1)[1].strip()
        for room, v in rooms_c.items():
            if str(room).strip().lower() == want:
                return mode, float(v)
        if mode not in _WARNED_MISSING_ROOMS:
            _WARNED_MISSING_ROOMS.add(mode)
            logger.warning(
                "INDOOR_COMFORT_AGGREGATE=%s but that room is not among the fresh rooms %s; using mean",
                mode, sorted(rooms_c),
            )
        return "mean", mean  # the named room is stale/absent → honest fallback
    return "mean", mean


def get_indoor_readings_range(start_utc_iso: str, end_utc_iso: str) -> list[dict[str, Any]]:
    """Per-reading rows in ``[start, end)`` (all rooms), oldest first. For the
    cockpit chart + the W2 thermal learner."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT captured_at, room, temp_c, source, quality
                   FROM room_temperature_history
                   WHERE captured_at >= ? AND captured_at < ?
                   ORDER BY captured_at""",
                (start_utc_iso, end_utc_iso),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def _device_key(r: dict[str, Any]) -> str:
    """Stable per-device identity for the log: prefer MAC (globally unique +
    stable across DHCP/rename), then device_id, then source, then room."""
    for k in ("mac", "device_id", "source", "room"):
        v = r.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return "unknown"


# Per-reading serialized payload ceiling. Legitimate sensor readings are a few
# hundred bytes; this only trips on abuse (the ingest token is on an internet-
# exposed device, #646) — extras are then dropped, known fields kept, so one
# bad device can't amplify storage without bound.
_DEVICE_LOG_MAX_PAYLOAD_BYTES = 4096

_DEVICE_LOG_KNOWN_FIELDS = (
    "captured_at", "temp_c", "humidity_pct", "pressure_hpa",
    "room", "source", "device_id", "mac", "quality",
)


def _finite_or_none(v: Any) -> float | None:
    """Coerce to float, dropping non-finite (NaN/Inf) — those serialize as the
    invalid-JSON token ``NaN`` and would poison every reader of the log."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _sanitize_payload(r: dict[str, Any]) -> dict[str, Any]:
    """A JSON-safe copy of a raw reading: non-finite floats → None (so the
    dumped payload is always valid JSON), and if the whole thing is oversized,
    keep only the known fields + a ``_truncated`` marker."""
    clean: dict[str, Any] = {}
    for k, v in r.items():
        if isinstance(v, float) and not math.isfinite(v):
            clean[k] = None
        else:
            clean[k] = v
    blob = json.dumps(clean, default=str, sort_keys=True)
    if len(blob.encode("utf-8")) > _DEVICE_LOG_MAX_PAYLOAD_BYTES:
        clean = {k: clean.get(k) for k in _DEVICE_LOG_KNOWN_FIELDS if k in clean}
        clean["_truncated"] = True
    return clean


def save_device_reading_log(readings: list[dict[str, Any]]) -> int:
    """Lossless per-device log of EVERYTHING a sensor sends (#540 W1c). Typed
    columns for the known metrics (temp/humidity/pressure/mac/device_id) plus
    ``payload_json`` holding the full raw reading, so any extra field survives
    with no migration. Idempotent on (device_key, dedup_key) where dedup_key is
    the device timestamp (or the server clock when the device sent none) — so a
    retry doesn't duplicate even for a timestamp-less device. ``received_at`` is
    always the server clock. Returns rows written."""
    written = 0
    received = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _lock:
        conn = get_connection()
        try:
            for r in readings:
                ts = _parse_iso_utc(r.get("captured_at"))
                captured = ts.strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None
                dedup = captured or received  # NEVER NULL → the PK actually dedups
                dev = _device_key(r)
                payload = _sanitize_payload(r)
                cur = conn.execute(
                    """INSERT OR IGNORE INTO device_reading_log
                       (received_at, captured_at, dedup_key, device_key, device_id,
                        mac, room, source, temp_c, humidity_pct, pressure_hpa, payload_json)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        received,
                        captured,
                        dedup,
                        dev,
                        (str(r["device_id"]).strip() if r.get("device_id") else None),
                        (str(r["mac"]).strip() if r.get("mac") else None),
                        (str(r["room"]) if r.get("room") else None),
                        (str(r["source"]) if r.get("source") else None),
                        _finite_or_none(r.get("temp_c")) if r.get("temp_c") is not None else None,
                        _finite_or_none(r.get("humidity_pct")) if r.get("humidity_pct") is not None else None,
                        _finite_or_none(r.get("pressure_hpa")) if r.get("pressure_hpa") is not None else None,
                        json.dumps(payload, default=str, sort_keys=True),
                    ),
                )
                written += cur.rowcount
            conn.commit()
        finally:
            conn.close()
    return written


def get_device_reading_log(
    device_key: str | None = None, hours: int = 24, limit: int = 5000
) -> list[dict[str, Any]]:
    """Recent raw device-log rows, newest first. Optionally filter to one
    device_key. ``payload_json`` is parsed back into a ``payload`` dict."""
    start = (datetime.now(UTC) - timedelta(hours=max(1, hours))).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _lock:
        conn = get_connection()
        try:
            # Newest by capture time (received_at ties within a batch); the
            # device timestamp is the honest ordering, server clock the fallback.
            if device_key:
                cur = conn.execute(
                    """SELECT * FROM device_reading_log
                       WHERE received_at >= ? AND device_key = ?
                       ORDER BY COALESCE(captured_at, received_at) DESC, received_at DESC
                       LIMIT ?""",
                    (start, device_key, int(limit)),
                )
            else:
                cur = conn.execute(
                    """SELECT * FROM device_reading_log
                       WHERE received_at >= ?
                       ORDER BY COALESCE(captured_at, received_at) DESC, received_at DESC
                       LIMIT ?""",
                    (start, int(limit)),
                )
            rows = []
            for r in cur.fetchall():
                d = dict(r)
                d.pop("dedup_key", None)   # internal dedup column, not for callers
                raw = d.pop("payload_json", None)
                try:
                    d["payload"] = json.loads(raw) if raw else None
                except (TypeError, ValueError):
                    d["payload"] = None
                rows.append(d)
            return rows
        finally:
            conn.close()


def list_sensor_devices() -> list[dict[str, Any]]:
    """One row per device ever seen: identity + last-seen + count + the latest
    value of each known metric. Powers a 'devices' overview (viewer).

    ``room``/``device_id``/``source`` are mutable labels — a device can be
    renamed in the ESPHome UI at runtime, and the same physical sensor then
    reports under a new ``room``. They therefore come from the device's LATEST
    reading, not ``MAX()``: an aggregate picks the alphabetically-largest label
    the device EVER sent, which froze the card at a retired name (a sensor
    renamed ``sala`` → ``corredor`` still displayed "sala", because 's' > 'c').

    "Latest" is ordered by ``received_at`` (server clock), NOT by the
    device-supplied ``captured_at``: a node whose SNTP hasn't synced can post a
    reading dated years ahead, and ordering on that would pin the card to
    whatever label it carried FOREVER — the same frozen-label bug, just with a
    rarer trigger. Ties (a batch shares one ``received_at``) fall through to
    ``captured_at`` so the freshest capture within a batch still wins.

    ``mac`` is aggregated only because it is degenerate within a group: when a
    device reports a MAC it IS the ``device_key`` (see ``_device_key``), so every
    row in the group carries the same one; when it doesn't, every row is NULL.
    CAVEAT: a device that sends NO mac is keyed on ``device_id``/``room``
    instead, so renaming THAT still splits it into a second group (and a second
    card). Only MAC-bearing devices are rename-proof.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT device_key,
                          MAX(mac)          AS mac,
                          COUNT(*)          AS n_readings,
                          MIN(received_at)  AS first_seen,
                          MAX(received_at)  AS last_seen
                   FROM device_reading_log
                   GROUP BY device_key
                   ORDER BY last_seen DESC"""
            )
            devices = [dict(r) for r in cur.fetchall()]
            # Attach the latest reading's labels + metrics per device (freshest row).
            for d in devices:
                latest = conn.execute(
                    """SELECT device_id, room, source,
                              temp_c, humidity_pct, pressure_hpa, captured_at, received_at
                       FROM device_reading_log WHERE device_key = ?
                       ORDER BY received_at DESC, COALESCE(captured_at, received_at) DESC
                       LIMIT 1""",
                    (d["device_key"],),
                ).fetchone()
                # device_key came from a GROUP BY over this same table on this
                # same connection, so a row always exists.
                row = dict(latest)
                d["device_id"] = row["device_id"]
                d["room"] = row["room"]
                d["source"] = row["source"]
                d["latest"] = {
                    k: row[k]
                    for k in ("temp_c", "humidity_pct", "pressure_hpa",
                              "captured_at", "received_at")
                }
            return devices
        finally:
            conn.close()


def get_indoor_summary(stale_minutes: int = 30, lookback_hours: int = 24) -> dict[str, Any]:
    """Compact latest-per-room indoor snapshot for the cockpit's consolidated
    /cockpit/now read (#540 W1). ONE window-function query → the freshest row per
    device within the lookback; freshness is computed per row (age > stale_minutes
    → stale). The mean is over FRESH rooms only (matches the LP). Cheap enough to
    ride the 20 s cockpit poll — it returns one row per device, not the history."""
    now = datetime.now(UTC)
    cutoff = (now - timedelta(hours=max(1, lookback_hours))).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT room, device_key, temp_c, humidity_pct, captured_at, received_at
                   FROM (
                     SELECT room, device_key, temp_c, humidity_pct, captured_at, received_at,
                            ROW_NUMBER() OVER (
                              PARTITION BY device_key
                              ORDER BY COALESCE(captured_at, received_at) DESC, received_at DESC
                            ) AS rn
                     FROM device_reading_log
                     WHERE received_at >= ?
                   ) WHERE rn = 1""",
                (cutoff,),
            )
            latest = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

    rooms: list[dict[str, Any]] = []
    fresh_temps: list[float] = []
    fresh_hums: list[float] = []
    newest_cap: str | None = None
    newest_rec: str | None = None
    for r in latest:
        ref = r.get("captured_at") or r.get("received_at")
        t = _parse_iso_utc(ref) if ref else None
        age_min = (now - t).total_seconds() / 60.0 if t is not None else None
        stale = age_min is None or age_min > stale_minutes
        rooms.append({
            "room": r.get("room") or r.get("device_key"),
            "temp_c": r.get("temp_c"),
            "humidity_pct": r.get("humidity_pct"),
            "stale": stale,
            "age_min": round(age_min, 1) if age_min is not None else None,
        })
        if not stale and r.get("temp_c") is not None:
            fresh_temps.append(float(r["temp_c"]))
            if r.get("humidity_pct") is not None:
                fresh_hums.append(float(r["humidity_pct"]))
        if r.get("received_at") and (newest_rec is None or r["received_at"] > newest_rec):
            newest_rec = r["received_at"]
        if r.get("captured_at") and (newest_cap is None or r["captured_at"] > newest_cap):
            newest_cap = r["captured_at"]

    rooms.sort(key=lambda x: (x["room"] or ""))
    mean_c = sum(fresh_temps) / len(fresh_temps) if fresh_temps else None
    hum = sum(fresh_hums) / len(fresh_hums) if fresh_hums else None
    # #820 — the single comfort temperature the LP/guard use, per
    # INDOOR_COMFORT_AGGREGATE, next to the plain mean the chart shows.
    comfort_mode: str | None = None
    comfort_c: float | None = None
    _by_room: dict[str, list[float]] = {}
    for x in rooms:
        if not x["stale"] and x.get("temp_c") is not None:
            _by_room.setdefault(str(x["room"]), []).append(float(x["temp_c"]))
    # one value per ROOM (two devices in a room must not shadow each other)
    fresh_rooms = {k: sum(v) / len(v) for k, v in _by_room.items()}
    if fresh_rooms:
        mean_c = sum(fresh_rooms.values()) / len(fresh_rooms)
        try:
            comfort_mode, comfort_c = aggregate_indoor_c(fresh_rooms)
        except Exception:  # noqa: BLE001 — a bad setting must not break the cockpit read
            comfort_mode, comfort_c = "mean", mean_c
    return {
        "mean_c": round(mean_c, 1) if mean_c is not None else None,
        "comfort_c": round(comfort_c, 1) if comfort_c is not None else None,
        "comfort_aggregate": comfort_mode,
        "humidity_pct": round(hum, 1) if hum is not None else None,
        "n_rooms": len(rooms),
        "n_fresh": len(fresh_temps),
        "stale": len(fresh_temps) == 0,
        "newest_captured_at": newest_cap,
        "newest_received_at": newest_rec,
        "rooms": rooms,
    }


def mean_fox_load_kwh_per_slot(limit: int = 60) -> float | None:
    """Mean half-hourly load kWh from Fox daily data (load_kwh / 48).

    Returns None when no Fox data is available.
    """
    rows = get_fox_energy_daily(limit=limit)
    vals = [float(r["load_kwh"]) / 48.0 for r in rows if r.get("load_kwh") and r["load_kwh"] > 0]
    if not vals:
        return None
    return sum(vals) / len(vals)


# ---------------------------------------------------------------------------
# V4: Fox ESS realtime snapshot (SoC, solar_power_kw, load_power_kw)
# Used by MPC intra-day re-optimisation to seed the LP initial state.
# ---------------------------------------------------------------------------

def save_pv_realtime_sample(
    captured_at: str,
    *,
    solar_power_kw: float | None = None,
    soc_pct: float | None = None,
    load_power_kw: float | None = None,
    grid_import_kw: float | None = None,
    grid_export_kw: float | None = None,
    battery_charge_kw: float | None = None,
    battery_discharge_kw: float | None = None,
    source: str = "heartbeat",
) -> bool:
    """Append a PV/load/SoC sample to ``pv_realtime_history``.

    Idempotent: ``INSERT OR IGNORE`` on the ``captured_at`` PRIMARY KEY so re-runs
    of the CSV backfill or duplicate heartbeat ticks don't double-count.
    Returns True if a row was inserted, False if it was a duplicate.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT OR IGNORE INTO pv_realtime_history
                   (captured_at, solar_power_kw, soc_pct, load_power_kw,
                    grid_import_kw, grid_export_kw, battery_charge_kw,
                    battery_discharge_kw, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    captured_at,
                    solar_power_kw,
                    soc_pct,
                    load_power_kw,
                    grid_import_kw,
                    grid_export_kw,
                    battery_charge_kw,
                    battery_discharge_kw,
                    source,
                ),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def add_presence_period(
    start_utc: str,
    end_utc: str,
    kind: str,
    note: str | None = None,
) -> int:
    """Insert a manual presence flag (home / travel / guests). Returns the new id."""
    if kind not in ("home", "travel", "guests"):
        raise ValueError(f"invalid presence kind {kind!r}")
    from datetime import UTC as _UTC, datetime as _dt
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT INTO presence_periods (start_utc, end_utc, kind, note, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (start_utc, end_utc, kind, note, _dt.now(_UTC).isoformat()),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()


def get_presence_at(when_utc: str) -> str:
    """Return the presence kind covering ``when_utc`` (most recent if overlapping). 'home' if none matches."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT kind FROM presence_periods
                   WHERE start_utc <= ? AND end_utc >= ?
                   ORDER BY id DESC LIMIT 1""",
                (when_utc, when_utc),
            )
            row = cur.fetchone()
            return str(row[0]) if row else "home"
        finally:
            conn.close()


def upsert_fox_realtime_snapshot(snap: dict[str, Any]) -> None:
    """Insert or replace the single realtime snapshot row (id=1).

    Expected keys: captured_at (ISO str), soc_pct (float), solar_power_kw (float|None),
    load_power_kw (float|None).
    """
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO fox_realtime_snapshot
                   (id, captured_at, soc_pct, solar_power_kw, load_power_kw)
                   VALUES (1, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     captured_at=excluded.captured_at,
                     soc_pct=excluded.soc_pct,
                     solar_power_kw=excluded.solar_power_kw,
                     load_power_kw=excluded.load_power_kw""",
                (
                    snap.get("captured_at"),
                    snap.get("soc_pct"),
                    snap.get("solar_power_kw"),
                    snap.get("load_power_kw"),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def get_fox_realtime_snapshot() -> dict[str, Any] | None:
    """Return the most recent Fox realtime snapshot, or None if not available.

    The snapshot is considered stale if captured more than 15 minutes ago.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("SELECT * FROM fox_realtime_snapshot WHERE id = 1")
            r = cur.fetchone()
            if not r:
                return None
            snap = dict(r)
            # Staleness check: reject if older than 15 min
            try:
                captured = datetime.fromisoformat(str(snap["captured_at"]).replace("Z", "+00:00"))
                if captured.tzinfo is None:
                    captured = captured.replace(tzinfo=UTC)
                age_s = (datetime.now(UTC) - captured).total_seconds()
                if age_s > 900:
                    return None
            except (ValueError, TypeError, OSError) as exc:
                logger.debug("fox_realtime_snapshot staleness check skipped: %s", exc)
                return None
            return snap
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# V6: notification_routes — per-AlertType routing, runtime-editable via MCP
# ---------------------------------------------------------------------------

def get_notification_route(alert_type: str) -> dict[str, Any] | None:
    """Return the notification_routes row for *alert_type*, or None if not found."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM notification_routes WHERE alert_type = ?", (alert_type,)
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def list_notification_routes() -> list[dict[str, Any]]:
    """Return all notification_routes rows ordered by severity then alert_type."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM notification_routes ORDER BY severity, alert_type"
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def upsert_notification_route(
    alert_type: str,
    *,
    enabled: bool | None = None,
    severity: str | None = None,
    target_override: str | None = None,
    channel_override: str | None = None,
    silent: bool | None = None,
    clear_target_override: bool = False,
    clear_channel_override: bool = False,
) -> None:
    """Create or update a notification_routes row.

    Only the supplied keyword arguments are written; others are left as-is on
    an existing row, or default-seeded on a new row.
    """
    import time
    now = time.time()
    with _lock:
        conn = get_connection()
        try:
            existing = conn.execute(
                "SELECT * FROM notification_routes WHERE alert_type = ?", (alert_type,)
            ).fetchone()
            if existing:
                parts = ["updated_at = ?"]
                args: list[Any] = [now]
                if enabled is not None:
                    parts.append("enabled = ?")
                    args.append(1 if enabled else 0)
                if severity is not None:
                    parts.append("severity = ?")
                    args.append(severity)
                if target_override is not None:
                    parts.append("target_override = ?")
                    args.append(target_override)
                if clear_target_override:
                    parts.append("target_override = NULL")
                if channel_override is not None:
                    parts.append("channel_override = ?")
                    args.append(channel_override)
                if clear_channel_override:
                    parts.append("channel_override = NULL")
                if silent is not None:
                    parts.append("silent = ?")
                    args.append(1 if silent else 0)
                args.append(alert_type)
                conn.execute(
                    f"UPDATE notification_routes SET {', '.join(parts)} WHERE alert_type = ?",
                    args,
                )
            else:
                conn.execute(
                    """INSERT INTO notification_routes
                       (alert_type, enabled, severity, target_override, channel_override, silent, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        alert_type,
                        1 if (enabled is not False) else 0,
                        severity or "reports",
                        target_override,
                        channel_override,
                        1 if silent else 0,
                        now,
                    ),
                )
            conn.commit()
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# V7: plan_consent — user-approval gate for proposed plans
# ---------------------------------------------------------------------------

def upsert_plan_consent(
    plan_id: str,
    plan_date: str,
    summary: str,
    expires_at: float,
    plan_hash: str | None = None,
) -> None:
    """Insert or replace a plan_consent row with status=pending_approval."""
    import time
    now = time.time()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO plan_consent
                   (plan_id, plan_date, status, proposed_at, expires_at, summary, plan_hash, created_at)
                   VALUES (?, ?, 'pending_approval', ?, ?, ?, ?, ?)
                   ON CONFLICT(plan_id) DO UPDATE SET
                     plan_date=excluded.plan_date,
                     status='pending_approval',
                     proposed_at=excluded.proposed_at,
                     approved_at=NULL,
                     rejected_at=NULL,
                     expires_at=excluded.expires_at,
                     summary=excluded.summary,
                     plan_hash=excluded.plan_hash""",
                (plan_id, plan_date, now, expires_at, summary, plan_hash, now),
            )
            conn.commit()
        finally:
            conn.close()


def get_plan_consent(plan_date: str) -> dict[str, Any] | None:
    """Return the most recent plan_consent row for *plan_date*, or None."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT * FROM plan_consent WHERE plan_date = ?
                   ORDER BY proposed_at DESC LIMIT 1""",
                (plan_date,),
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def mark_plan_notified(plan_id: str, ts: float | None = None) -> bool:
    """Record that a PLAN_PROPOSED hook was delivered for *plan_id*.

    Updates `plan_consent.last_notified_at`, consulted by the debounce in
    `_write_plan_consent`. Returns True if a row was updated.
    """
    import time
    now = ts if ts is not None else time.time()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "UPDATE plan_consent SET last_notified_at=? WHERE plan_id=?",
                (now, plan_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def approve_plan(plan_id: str) -> bool:
    """Set plan_consent status to approved. Returns True if a row was updated."""
    import time
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """UPDATE plan_consent
                   SET status='approved', approved_at=?
                   WHERE plan_id=? AND status='pending_approval'""",
                (time.time(), plan_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def reject_plan(plan_id: str) -> bool:
    """Set plan_consent status to rejected and delete pending action_schedule rows.

    Returns True if a row was updated.
    """
    import time
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT plan_date FROM plan_consent WHERE plan_id=?", (plan_id,)
            ).fetchone()
            if row:
                plan_date = row["plan_date"]
                conn.execute(
                    "DELETE FROM action_schedule WHERE date=? AND status='pending'",
                    (plan_date,),
                )
            cur = conn.execute(
                """UPDATE plan_consent
                   SET status='rejected', rejected_at=?
                   WHERE plan_id=? AND status='pending_approval'""",
                (time.time(), plan_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# V9: daikin_telemetry — physics-estimator seed + live-fetch audit trail (#55)
# ---------------------------------------------------------------------------


def insert_daikin_telemetry(row: dict[str, Any]) -> None:
    """Insert a Daikin telemetry row (``source='live'`` or ``'estimate'``).

    Defaults ``fetched_at`` to "now" when not supplied. Missing numeric fields
    become NULL — the table's seed row for the estimator walk is the most
    recent ``source='live'`` entry, so only the tank/indoor/outdoor temps need
    to be populated for physics to work.
    """
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO daikin_telemetry
                   (fetched_at, source, tank_temp_c, indoor_temp_c, outdoor_temp_c,
                    tank_target_c, lwt_actual_c, mode, weather_regulation,
                    is_on, tank_on, holiday_active, tank_holiday_active)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    float(row.get("fetched_at") or datetime.now(UTC).timestamp()),
                    str(row.get("source", "live")),
                    row.get("tank_temp_c"),
                    row.get("indoor_temp_c"),
                    row.get("outdoor_temp_c"),
                    row.get("tank_target_c"),
                    row.get("lwt_actual_c"),
                    row.get("mode"),
                    int(row["weather_regulation"])
                    if row.get("weather_regulation") is not None
                    else None,
                    *(
                        int(bool(row[k])) if row.get(k) is not None else None
                        for k in ("is_on", "tank_on", "holiday_active", "tank_holiday_active")
                    ),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def insert_dhw_shadow(row: dict[str, Any]) -> None:
    """Record one LP-owned economic shadow solve (#714)."""
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO dhw_lp_shadow_log
                   (run_at_utc, day, cost_pinned_p, cost_lp_owned_p, delta_p,
                    comfort_deficit_c, horizon_days, terminal_credit_p,
                    e_dhw_fixed_kwh, e_dhw_lp_kwh, n_tank_rows)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (row["run_at_utc"], row["day"], row["cost_pinned_p"],
                 row["cost_lp_owned_p"], row["delta_p"], row["comfort_deficit_c"],
                 row.get("horizon_days"), row.get("terminal_credit_p"),
                 row.get("e_dhw_fixed_kwh"), row.get("e_dhw_lp_kwh"),
                 row.get("n_tank_rows")),
            )
            conn.commit()
        finally:
            conn.close()


def get_dhw_shadow_rows(since_day: str) -> list[dict[str, Any]]:
    """Shadow rows on or after ``since_day`` (local ISO date), oldest first."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM dhw_lp_shadow_log WHERE day >= ? ORDER BY run_at_utc ASC",
                (since_day,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def upsert_dhw_calibration(component: str, *, status: str, payload: dict[str, Any],
                           n_samples: int | None = None, r2: float | None = None,
                           window_days: int | None = None) -> None:
    """Store one component of the DHW calibration (#714). One row per component,
    replaced each run — a skipped fit overwrites with ``status='skipped'`` and the
    reader falls back to the databook, so a stale value can never silently steer."""
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO dhw_calibration
                   (component, fitted_at_utc, status, payload_json, n_samples, r2, window_days)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(component) DO UPDATE SET
                     fitted_at_utc=excluded.fitted_at_utc, status=excluded.status,
                     payload_json=excluded.payload_json, n_samples=excluded.n_samples,
                     r2=excluded.r2, window_days=excluded.window_days""",
                (component, datetime.now(UTC).isoformat(), status,
                 json.dumps(payload, default=str), n_samples, r2, window_days),
            )
            conn.commit()
        finally:
            conn.close()


def get_dhw_calibration(component: str) -> dict[str, Any] | None:
    """One DHW calibration component, or None if never fitted. ``payload`` is the
    parsed JSON; ``status``/``fitted_at_utc`` sit alongside it."""
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute(
                "SELECT status, fitted_at_utc, payload_json, n_samples, r2, window_days "
                "FROM dhw_calibration WHERE component = ?", (component,)
            ).fetchone()
            if not r:
                return None
            try:
                payload = json.loads(r["payload_json"])
            except (TypeError, ValueError):
                payload = {}
            return {
                "status": r["status"], "fitted_at_utc": r["fitted_at_utc"],
                "payload": payload, "n_samples": r["n_samples"], "r2": r["r2"],
                "window_days": r["window_days"],
            }
        finally:
            conn.close()


def get_outdoor_temps_range(
    start_epoch: float, end_epoch: float
) -> list[tuple[float, float]]:
    """``(fetched_at, outdoor_temp_c)`` LIVE rows in ``[start, end)``, ascending.

    Feeds the DHW tank-coast fit's hot/cold stratification: the airing cupboard's
    effective ambient tracks the house, which tracks outdoors, so pooling a July
    night and a January night under ONE constant ambient is what pushes that
    parameter out of its physical bounds.

    MEASURED outdoor, not forecast — the same echo-trap discipline as the tank
    readers. ``source='live'`` only; the physics-estimator rows carry a modelled
    outdoor and would feed the model its own output back."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT fetched_at, outdoor_temp_c FROM daikin_telemetry "
                "WHERE fetched_at >= ? AND fetched_at < ? "
                "AND outdoor_temp_c IS NOT NULL AND source = 'live' "
                "ORDER BY fetched_at ASC",
                (start_epoch, end_epoch),
            )
            return [(float(r[0]), float(r[1])) for r in cur.fetchall()]
        finally:
            conn.close()


def get_daily_mean_outdoor_c(since_day_iso: str) -> dict[str, float]:
    """Mean LIVE outdoor temperature per UTC day since ``since_day_iso`` — the
    seasonal classifier for the DHW shadow's winter watch (#714). UTC days are fine
    for a seasonal question; live rows only for the usual echo reason."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT date(fetched_at,'unixepoch') d, AVG(outdoor_temp_c) t "
                "FROM daikin_telemetry WHERE source='live' AND outdoor_temp_c IS NOT NULL "
                "AND date(fetched_at,'unixepoch') >= ? GROUP BY d",
                (since_day_iso,),
            )
            return {str(r[0]): float(r[1]) for r in cur.fetchall()}
        finally:
            conn.close()


def get_tank_temps_range(start_epoch: float, end_epoch: float) -> list[tuple[float, float]]:
    """``(fetched_at, tank_temp_c)`` LIVE rows in ``[start, end)``, ascending.

    Bounded form of :func:`get_tank_temps_since` for the DHW calibration (#714),
    which fits UA and the tank's ambient over a fixed historical window rather
    than "everything since". ``source='live'`` only, and for a reason that is the
    whole point of the rewrite: the physics-estimator rows (``source='estimate'``)
    are MODELLED from the very constants this feeds, so admitting them would teach
    the learner its own assumptions — the echo trap that produced two false
    findings on the first attempt (#719)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT fetched_at, tank_temp_c FROM daikin_telemetry "
                "WHERE fetched_at >= ? AND fetched_at < ? AND tank_temp_c IS NOT NULL "
                "AND source = 'live' "
                "ORDER BY fetched_at ASC",
                (start_epoch, end_epoch),
            )
            return [(float(r[0]), float(r[1])) for r in cur.fetchall()]
        finally:
            conn.close()


def get_tank_temp_targets_range(
    start_epoch: float, end_epoch: float
) -> list[tuple[float, float, float]]:
    """``(fetched_at, tank_temp_c, tank_target_c)`` LIVE rows in ``[start, end)``,
    ascending — rows where BOTH temperatures are present. Feeds the reheat-
    differential fit (#732): the firmware's deadband is observable exactly at
    the moments the commanded target steps while the tank temperature is known.
    ``source='live'`` only, same echo-trap discipline as get_tank_temps_range."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT fetched_at, tank_temp_c, tank_target_c FROM daikin_telemetry "
                "WHERE fetched_at >= ? AND fetched_at < ? "
                "AND tank_temp_c IS NOT NULL AND tank_target_c IS NOT NULL "
                "AND source = 'live' "
                "ORDER BY fetched_at ASC",
                (start_epoch, end_epoch),
            )
            return [(float(r[0]), float(r[1]), float(r[2])) for r in cur.fetchall()]
        finally:
            conn.close()


def get_powerful_action_windows(start_iso: str, end_iso: str) -> list[tuple[str, str]]:
    """``(start_time, end_time)`` of Daikin action rows commanded with
    ``tank_powerful`` in the window (#732). Powerful forces a DHW lift at ANY
    Δ, so the reheat-differential fit must exclude target steps inside these
    windows — telemetry alone cannot see the flag. Matches boosts, guests-mode
    warmups and manual overrides alike; status doesn't matter (a cancelled row
    may still have fired its PATCH before cancellation)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT start_time, end_time FROM action_schedule "
                "WHERE device = 'daikin' AND end_time >= ? AND start_time <= ? "
                "AND params LIKE '%\"tank_powerful\": true%'",
                (start_iso, end_iso),
            )
            return [(str(r[0]), str(r[1])) for r in cur.fetchall()]
        finally:
            conn.close()


def get_deadband_force_powerful_times(start_iso: str, end_iso: str) -> list[str]:
    """Timestamps of #735 deadband-force fires that took the Powerful FALLBACK
    (``mechanism='powerful'``) in the window (#739).

    These fires mutate only the in-memory apply params — the stored
    action_schedule row deliberately keeps ``tank_powerful: false`` (no
    crosstalk with the #619 stall backoff or the #386 gesture comparison) — so
    :func:`get_powerful_action_windows` cannot see them. Without this the
    reheat-differential fit reads each one as "heated at Δ < deadband" and the
    threshold drifts down, in exactly the #735 incident direction.

    ``hp_target_lift`` fires are intentionally NOT matched: those heat via the
    firmware's real thermostat (Δ = cliff − tank cleared the deadband), so they
    are legitimate, informative episodes for the fit."""
    with _lock:
        conn = get_connection()
        try:
            # NB the LIKE pattern is coupled to log_action's json.dumps default
            # separators (', ', ': '); a move to compact separators would make
            # this match nothing, silently. test_get_deadband_force_powerful_times
            # round-trips through log_action to pin that.
            cur = conn.execute(
                "SELECT timestamp FROM action_log "
                "WHERE action = 'warmup_deadband_force' "
                "AND params LIKE '%\"mechanism\": \"powerful\"%' "
                "AND timestamp >= ? AND timestamp <= ?",
                (start_iso, end_iso),
            )
            return [str(r[0]) for r in cur.fetchall()]
        finally:
            conn.close()


def get_tank_temps_since(since_epoch: float) -> list[tuple[float, float]]:
    """``(fetched_at, tank_temp_c)`` LIVE rows with a non-null tank temperature
    at or after *since_epoch*, ascending. Feeds the evening shower-drawdown
    detector (state_machine._check_dhw_shower_drawdown): the window max is the
    pre-shower hold temperature and the newest rows confirm the drop.

    ``source='live'`` ONLY — the physics-estimator rows (``source='estimate'``,
    written when the Daikin quota is exhausted) model smooth standing-loss
    decay from a seed and by construction cannot see a shower draw; letting
    one into the confirmation pair would veto genuine detections."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT fetched_at, tank_temp_c FROM daikin_telemetry "
                "WHERE fetched_at >= ? AND tank_temp_c IS NOT NULL "
                "AND source = 'live' "
                "ORDER BY fetched_at ASC",
                (since_epoch,),
            )
            return [(float(r[0]), float(r[1])) for r in cur.fetchall()]
        finally:
            conn.close()


def get_daikin_telemetry_range(start_epoch: float, end_epoch: float, *, source: str = "live") -> list[dict[str, Any]]:
    """Telemetry rows with ``fetched_at`` in ``[start, end)`` (epoch seconds), oldest first."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM daikin_telemetry WHERE source = ? AND fetched_at >= ? AND fetched_at < ? "
                "ORDER BY fetched_at",
                (source, float(start_epoch), float(end_epoch)),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_recent_daikin_telemetry(*, source: str = "live", limit: int = 2) -> list[dict[str, Any]]:
    """Newest-first daikin_telemetry rows for ``source`` (#929 tank roll-forward)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM daikin_telemetry WHERE source = ? "
                "ORDER BY fetched_at DESC LIMIT ?",
                (source, int(limit)),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_latest_daikin_telemetry(
    *, source: str | None = None
) -> dict[str, Any] | None:
    """Return the most recent daikin_telemetry row, optionally filtered by source.

    ``source='live'`` gives the seed the estimator walks forward from.
    ``source=None`` returns whichever row is newest (live or estimate).
    """
    with _lock:
        conn = get_connection()
        try:
            if source:
                cur = conn.execute(
                    "SELECT * FROM daikin_telemetry WHERE source = ? "
                    "ORDER BY fetched_at DESC LIMIT 1",
                    (source,),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM daikin_telemetry ORDER BY fetched_at DESC LIMIT 1"
                )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# V10: runtime_settings — user-editable tunables that take effect without restart.
# Values are stored as TEXT (the service layer handles coercion). A ``None`` read
# is the signal to fall back to the env-derived default in ``src/runtime_settings.py``.
# ---------------------------------------------------------------------------


def get_runtime_setting(key: str) -> str | None:
    """Return the string value for *key*, or None if the row is absent.

    Returns None (forcing the env-default fallback) when the table hasn't been
    created yet — tests and early-boot code exercise config properties before
    ``init_db`` has run, and a missing ``runtime_settings`` table must not
    crash those paths.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT value FROM runtime_settings WHERE key = ?", (key,)
            )
            r = cur.fetchone()
            return str(r[0]) if r else None
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()


def set_runtime_setting(key: str, value: str) -> None:
    """Upsert *value* for *key* with an UTC timestamp. ``value`` must be pre-validated
    by the caller — this layer is purely persistence."""
    ts = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO runtime_settings (key, value, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET
                     value=excluded.value,
                     updated_at=excluded.updated_at""",
                (key, value, ts),
            )
            conn.commit()
        finally:
            conn.close()


def delete_runtime_setting(key: str) -> bool:
    """Remove the row for *key* so reads fall back to the env default. Returns
    True when a row was deleted."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("DELETE FROM runtime_settings WHERE key = ?", (key,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def list_runtime_settings() -> list[dict[str, Any]]:
    """Return all runtime_settings rows as ``{key, value, updated_at}`` dicts."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT key, value, updated_at FROM runtime_settings ORDER BY key"
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# V11: LP snapshots + forecast history + config audit (cockpit History replay)
# ---------------------------------------------------------------------------

def save_lp_snapshots(
    run_id: int,
    inputs_row: dict[str, Any],
    solution_rows: list[dict[str, Any]],
) -> None:
    """Persist one LP run's inputs + per-slot solution in a single transaction.

    ``run_id`` is ``optimizer_log.id`` returned by :func:`log_optimizer_run`.
    ``inputs_row`` keys map 1:1 onto ``lp_inputs_snapshot`` columns.
    Each element of ``solution_rows`` maps 1:1 onto ``lp_solution_snapshot`` columns
    (excluding ``id`` and ``run_id`` which are filled here).
    """
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO lp_inputs_snapshot
                   (run_id, run_at_utc, plan_date, horizon_hours,
                    soc_initial_kwh, tank_initial_c, indoor_initial_c,
                    soc_source, tank_source, indoor_source,
                    base_load_json, micro_climate_offset_c, forecast_fetch_at_utc, exogenous_snapshot_json, config_snapshot_json,
                    price_quantize_p, peak_threshold_p, cheap_threshold_p,
                    daikin_control_mode, optimization_preset, energy_strategy_mode, lp_status,
                    soc_measured_kwh, tank_measured_c)
                   VALUES (:run_id, :run_at_utc, :plan_date, :horizon_hours,
                           :soc_initial_kwh, :tank_initial_c, :indoor_initial_c,
                           :soc_source, :tank_source, :indoor_source,
                           :base_load_json, :micro_climate_offset_c, :forecast_fetch_at_utc, :exogenous_snapshot_json, :config_snapshot_json,
                           :price_quantize_p, :peak_threshold_p, :cheap_threshold_p,
                           :daikin_control_mode, :optimization_preset, :energy_strategy_mode, :lp_status,
                           :soc_measured_kwh, :tank_measured_c)""",
                {
                    "run_id": run_id,
                    "forecast_fetch_at_utc": inputs_row.get("forecast_fetch_at_utc"),
                    "exogenous_snapshot_json": inputs_row.get("exogenous_snapshot_json"),
                    "lp_status": inputs_row.get("lp_status"),
                    "soc_measured_kwh": inputs_row.get("soc_measured_kwh"),
                    "tank_measured_c": inputs_row.get("tank_measured_c"),
                    **inputs_row,
                },
            )
            for row in solution_rows:
                conn.execute(
                    """INSERT OR REPLACE INTO lp_solution_snapshot
                       (run_id, slot_index, slot_time_utc, price_p,
                        import_kwh, export_kwh, charge_kwh, discharge_kwh,
                        pv_use_kwh, pv_curtail_kwh, pv_forecast_kwh, dhw_kwh, space_kwh,
                        soc_kwh, tank_temp_c, indoor_temp_c, outdoor_temp_c, lwt_offset_c)
                       VALUES (:run_id, :slot_index, :slot_time_utc, :price_p,
                               :import_kwh, :export_kwh, :charge_kwh, :discharge_kwh,
                               :pv_use_kwh, :pv_curtail_kwh, :pv_forecast_kwh, :dhw_kwh, :space_kwh,
                               :soc_kwh, :tank_temp_c, :indoor_temp_c, :outdoor_temp_c, :lwt_offset_c)""",
                    # `pv_forecast_kwh` last so it's always bound (None when a
                    # caller's row omits it) without a KeyError on **row.
                    {"run_id": run_id, **row, "pv_forecast_kwh": row.get("pv_forecast_kwh")},
                )
            conn.commit()
        finally:
            conn.close()


def get_lp_solution_slots(run_id: int) -> list[dict[str, Any]]:
    """Return all slot rows for a given run_id, ordered by slot_index."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM lp_solution_snapshot WHERE run_id = ? ORDER BY slot_index",
                (run_id,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def _parse_iso_utc(s: str | None) -> datetime | None:
    """Parse an ISO timestamp (``...Z`` or ``+00:00``) to an aware UTC datetime."""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


# Numeric lp_solution_snapshot columns that may be stitched per-slot. Whitelisted
# so the column name can be interpolated into SQL safely (never user-supplied).
_STITCHABLE_LP_FIELDS = frozenset({
    "pv_forecast_kwh", "import_kwh", "export_kwh", "charge_kwh", "discharge_kwh",
    "pv_use_kwh", "dhw_kwh", "space_kwh", "soc_kwh", "tank_temp_c", "lwt_offset_c",
})


def committed_lp_field_by_slot(day: date, field: str) -> dict[str, float]:
    """Per-slot committed value of an ``lp_solution_snapshot`` column for ``day``.

    The latest LP solve only covers ``run_at → horizon``, so a single snapshot
    leaves a hole over the morning by evening. This STITCHES across every solve
    of the day: for each slot it returns the column from the most recent solve
    whose ``run_at <= slot_start`` (the plan as known when the slot began); if
    none qualifies (the day's first solve fired after that slot), it falls back
    to the EARLIEST solve that covered the slot. Future slots naturally resolve
    to the latest committed plan (their start is after every run_at).

    ``field`` must be one of :data:`_STITCHABLE_LP_FIELDS` (whitelisted — the
    name is interpolated into SQL). Returns ``{slot_time_utc (stored form):
    value}``. Empty on error or unknown field.
    """
    if field not in _STITCHABLE_LP_FIELDS:
        logger.warning("committed_lp_field_by_slot: refusing unknown field %r", field)
        return {}
    day_start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    day_end = day_start + timedelta(days=1)
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                f"""SELECT s.slot_time_utc, s.{field}, o.run_at
                   FROM lp_solution_snapshot s
                   JOIN optimizer_log o ON s.run_id = o.id
                   WHERE s.slot_time_utc >= ? AND s.slot_time_utc < ?
                     AND s.{field} IS NOT NULL""",
                (day_start.isoformat(), day_end.isoformat()),
            ).fetchall()
        except sqlite3.Error as e:
            logger.warning("committed_lp_field_by_slot(%s) query failed: %s", field, e)
            return {}
        finally:
            conn.close()

    # Per slot, pick: latest eligible run (run_at <= slot_start); else earliest.
    best: dict[str, tuple[datetime, float, bool]] = {}
    for slot_iso, val, run_at in rows:
        slot_dt = _parse_iso_utc(slot_iso)
        run_dt = _parse_iso_utc(run_at)
        if slot_dt is None or run_dt is None:
            continue
        eligible = run_dt <= slot_dt
        cur = best.get(slot_iso)
        if cur is None:
            best[slot_iso] = (run_dt, float(val), eligible)
            continue
        c_run, _c_val, c_elig = cur
        if eligible and not c_elig:
            best[slot_iso] = (run_dt, float(val), True)  # eligible beats not
        elif eligible and c_elig:
            if run_dt > c_run:  # most recent value known at slot start
                best[slot_iso] = (run_dt, float(val), True)
        elif (not eligible) and (not c_elig):
            if run_dt < c_run:  # earliest value ever planned for the slot
                best[slot_iso] = (run_dt, float(val), False)
        # else: keep the existing eligible row over a non-eligible newcomer
    return {k: v[1] for k, v in best.items()}


# The first day planned ENTIRELY under the flat physical PV rail (#762). Slots
# before this were committed under the old per-hour sinusoid ceiling, which
# clipped them at 1.32-1.43 kWh — stamping today's rail onto those rows would
# present a censored forecast as a clean one. They stay NULL and are excluded
# from bias training for their remaining retention life.
#
# NB this is the deploy day PLUS ONE, deliberately. The rollout landed midday on
# 2026-07-24, so that day is MIXED: its morning slots were committed under the
# old rail and two of them (11:00, 11:30 UTC) sit pinned at the old 1.322 value.
# A cutover of the deploy date itself would have stamped those censored slots
# clean and fed them straight back into the corrector — the very thing the
# cutover exists to prevent. A partially-old day is an untrustworthy day.
PV_FLAT_RAIL_SINCE = date(2026, 7, 25)


def committed_pv_forecast_by_slot(day: date) -> dict[str, float]:
    """Per-slot committed PV-generation forecast for ``day`` (issue #462).

    Thin wrapper over :func:`committed_lp_field_by_slot` for ``pv_forecast_kwh``
    — kept as a named entry point for the many existing callers (/pv/today,
    rebuild_pv_error_log_for_date). Returns ``{slot_time_utc: pv_forecast_kwh}``.
    """
    return committed_lp_field_by_slot(day, "pv_forecast_kwh")


def rebuild_pv_error_log_for_date(day: date) -> int:
    """Persist per-slot committed-forecast-vs-actual rows for ``day`` (#462).

    Joins the stitched committed forecast (:func:`committed_pv_forecast_by_slot`)
    with the realised half-hour solar roll-up. One row per slot that has a
    forecast and/or an actual; idempotent on ``slot_time_utc``. Returns rows
    written. Best-effort: callers (the nightly cron) swallow exceptions.
    """
    forecast = committed_pv_forecast_by_slot(day)
    try:
        actual = half_hourly_solar_kwh_for_day(day)
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("rebuild_pv_error_log: actual roll-up failed for %s: %s", day, e)
        actual = {}
    # actual_map keys are Z-form; forecast keys are stored (+00:00) form. Index
    # both by a canonical Z key so they line up.
    def _z(s: str) -> str:
        dt = _parse_iso_utc(s)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else s
    f_by_z = {_z(k): v for k, v in forecast.items()}
    a_by_z = {_z(k): v for k, v in actual.items()}
    built_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Stamp the rail in force so censoring is a recorded fact, not something
    # the bias learner has to re-derive from a ceiling that may since have
    # moved (#762). The rail is a flat physical bound, so stamping it at
    # rebuild time (the day after the slot) is stable.
    #
    # But ONLY for days actually planned under the flat rail. Rebuilding an
    # older day would stamp today's rail onto a forecast committed under the
    # old per-hour sinusoid one — which clipped at 1.32-1.43 — so those rows
    # would compare clean against 2.59 and silently re-enter training. A
    # back-rebuild is the obvious response to seeing `unstamped_slots_excluded`
    # in the logs, so this has to be safe by construction, not by convention.
    if day < PV_FLAT_RAIL_SINCE:
        ceiling = None
    else:
        try:
            from .weather import pv_slot_ceiling_kwh

            ceiling = pv_slot_ceiling_kwh()
        except Exception as e:  # pragma: no cover — defensive
            # NULL reads as "unknown" and permanently excludes the day from
            # bias training, so this must not be silent.
            logger.warning(
                "rebuild_pv_error_log: could not resolve the PV rail for %s (%s); "
                "rows written unstamped and will be excluded from bias training", day, e,
            )
            ceiling = None
    written = 0
    with _lock:
        conn = get_connection()
        try:
            for slot_z in sorted(set(f_by_z) | set(a_by_z)):
                f = f_by_z.get(slot_z)
                a = a_by_z.get(slot_z)
                err = (a - f) if (a is not None and f is not None) else None
                conn.execute(
                    """INSERT INTO pv_error_log
                         (slot_time_utc, run_id, forecast_kwh, actual_kwh, error_kwh,
                          built_at_utc, ceiling_kwh)
                       VALUES (?, NULL, ?, ?, ?, ?, ?)
                       ON CONFLICT(slot_time_utc) DO UPDATE SET
                         forecast_kwh=excluded.forecast_kwh,
                         actual_kwh=excluded.actual_kwh,
                         error_kwh=excluded.error_kwh,
                         built_at_utc=excluded.built_at_utc,
                         ceiling_kwh=excluded.ceiling_kwh""",
                    (slot_z, f, a, err, built_at, ceiling),
                )
                written += 1
            conn.commit()
        except sqlite3.Error as e:
            logger.warning("rebuild_pv_error_log write failed for %s: %s", day, e)
        finally:
            conn.close()
    return written


def committed_dhw_forecast_by_bucket(day: date) -> dict[int, float]:
    """Committed LP DHW forecast for LOCAL ``day``, summed into 2-hour buckets.

    2026-07-02 LP audit (PR C): DHW was the largest UNMONITORED forecast stream
    (load_error_log + pv_error_log exist; DHW didn't). Granularity is the 2-hour
    bucket because that is what the Daikin consumption API provides. Stitch rule
    per slot mirrors :func:`committed_load_forecast_by_slot`: most recent solve
    whose ``run_at <= slot_start``; else the earliest that covered it.
    Returns ``{bucket_idx 0..11: kwh}``; empty on error.
    """
    tz = ZoneInfo(config.BULLETPROOF_TIMEZONE)
    day_start_local = datetime(day.year, day.month, day.day, tzinfo=tz)
    day_end_local = day_start_local + timedelta(days=1)
    q_from = day_start_local.astimezone(UTC).isoformat()
    q_to = day_end_local.astimezone(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                """SELECT s.slot_time_utc, s.dhw_kwh, i.run_at_utc
                   FROM lp_solution_snapshot s
                   JOIN lp_inputs_snapshot i ON i.run_id = s.run_id
                   WHERE s.slot_time_utc >= ? AND s.slot_time_utc < ?
                     AND s.dhw_kwh IS NOT NULL""",
                (q_from, q_to),
            ).fetchall()
        except sqlite3.Error as e:
            logger.warning("committed_dhw_forecast_by_bucket query failed: %s", e)
            return {}
        finally:
            conn.close()

    # slot -> (eligible, run_dt, kwh); eligible = run_at <= slot_start
    best: dict[str, tuple[bool, datetime, float]] = {}
    for slot_iso, dhw, run_at in rows:
        slot_dt = _parse_iso_utc(slot_iso)
        run_dt = _parse_iso_utc(run_at)
        if slot_dt is None or run_dt is None:
            continue
        eligible = run_dt <= slot_dt
        cur = best.get(slot_iso)
        cand = (eligible, run_dt, float(dhw or 0.0))
        if cur is None:
            best[slot_iso] = cand
        elif eligible and (not cur[0] or run_dt > cur[1]):
            best[slot_iso] = cand           # latest eligible wins
        elif not eligible and not cur[0] and run_dt < cur[1]:
            best[slot_iso] = cand           # else earliest covering solve

    out: dict[int, float] = {}
    for slot_iso, (_e, _r, kwh) in best.items():
        slot_dt = _parse_iso_utc(slot_iso)
        if slot_dt is None:
            continue
        loc = slot_dt.astimezone(tz)
        if loc.date() != day:
            continue
        out[loc.hour // 2] = out.get(loc.hour // 2, 0.0) + kwh
    return out


def rebuild_dhw_error_log_for_date(day: date) -> int:
    """Persist per-2h-bucket committed-DHW-forecast-vs-actual rows for LOCAL
    ``day``. Actuals come from ``daikin_consumption_2hourly.kwh_dhw`` (written
    by the 02:35 UTC rollup); a NULL split stays NULL (missing ≠ zero — the
    bias learner must not read an absent Daikin split as "measured 0").
    Idempotent on ``(day, bucket_idx)``; returns rows written. Best-effort:
    the nightly cron swallows exceptions.

    Also stamps ``applied_factor`` (the dhw_bucket_bias normalized factor in
    force for the day's forecasts — 1.0 while disabled) and ``mode``. The
    stamp MUST happen before the same cron's bias refresh moves the table,
    and a re-run never overwrites an existing stamp (COALESCE): the factor in
    force at commit time is a historical fact, not a recomputable one.
    """
    forecast = committed_dhw_forecast_by_bucket(day)
    built_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    mode = (getattr(config, "OPTIMIZATION_PRESET", None) or "normal").strip().lower()
    # The current in-force factors describe "now-ish" only. A catch-up
    # rebuild of an OLDER day must stamp 1.0: those days were committed
    # under whatever table was live back then (usually none — the corrector
    # ships disabled), and stamping today's factors would make the learner
    # de-bias raw history by a factor that was never applied (round-2
    # finding: enable + multi-day catch-up would poison a full window).
    in_force: dict[int, float] = {}
    try:
        tz_local = ZoneInfo(getattr(config, "BULLETPROOF_TIMEZONE", "Europe/London"))
        if day >= datetime.now(tz_local).date() - timedelta(days=1):
            from .dhw_bias import factors_in_force
            in_force = factors_in_force(mode)
    except Exception:  # pragma: no cover - defensive
        in_force = {}
    written = 0
    with _lock:
        conn = get_connection()
        try:
            actual = {
                int(b): (float(k) if k is not None else None)
                for b, k in conn.execute(
                    "SELECT bucket_idx, kwh_dhw FROM daikin_consumption_2hourly WHERE date=?",
                    (day.isoformat(),),
                ).fetchall()
            }
            for b in sorted(set(forecast) | set(actual)):
                f = forecast.get(b)
                a = actual.get(b)
                err = (a - f) if (a is not None and f is not None) else None
                conn.execute(
                    """INSERT INTO dhw_error_log
                         (day, bucket_idx, forecast_kwh, actual_kwh, error_kwh,
                          built_at_utc, applied_factor, mode)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(day, bucket_idx) DO UPDATE SET
                         forecast_kwh=excluded.forecast_kwh,
                         actual_kwh=excluded.actual_kwh,
                         error_kwh=excluded.error_kwh,
                         built_at_utc=excluded.built_at_utc,
                         applied_factor=COALESCE(dhw_error_log.applied_factor,
                                                 excluded.applied_factor),
                         mode=COALESCE(dhw_error_log.mode, excluded.mode)""",
                    (day.isoformat(), b, f, a, err, built_at,
                     float(in_force.get(b, 1.0)), mode),
                )
                written += 1
            conn.commit()
        except sqlite3.Error as e:
            logger.warning("rebuild_dhw_error_log(%s) failed: %s", day, e)
        finally:
            conn.close()
    return written


def get_dhw_error_log_range(start_day_iso: str, end_day_iso: str) -> list[dict[str, Any]]:
    """Per-(day, bucket) forecast/actual/error rows with ``day`` in the
    inclusive local-date range, for the dhw_bucket_bias corrector.
    ``applied_factor``/``mode`` may be NULL on pre-migration rows."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT day, bucket_idx, forecast_kwh, actual_kwh, error_kwh,
                          applied_factor, mode
                   FROM dhw_error_log
                   WHERE day >= ? AND day <= ?
                   ORDER BY day, bucket_idx""",
                (start_day_iso, end_day_iso),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def committed_load_forecast_by_slot(day: date) -> dict[str, tuple[float, float]]:
    """Per-slot committed (total, base) LOAD forecast for ``day``.

    ``total`` = ``base_load_json[slot_index] + dhw_kwh + space_kwh`` (the full
    household load the LP committed to). ``base`` = ``base_load_json[slot_index]``
    alone — the LP's exogenous residual-load input, i.e. the quantity the load
    profile forecasts and a future recent-bias corrector would target.

    Stitched per slot the same way as :func:`committed_lp_field_by_slot` and the
    PV path: for each slot, use the most recent solve whose ``run_at <= slot_start``
    (the plan as known when the slot began); if none qualifies, the earliest solve
    that covered it. Returns ``{slot_time_utc (stored form): (total, base)}``.
    Empty on error.
    """
    day_start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    day_end = day_start + timedelta(days=1)
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                """SELECT s.slot_time_utc, s.slot_index, s.run_id,
                          s.dhw_kwh, s.space_kwh, i.base_load_json, i.run_at_utc
                   FROM lp_solution_snapshot s
                   JOIN lp_inputs_snapshot i ON i.run_id = s.run_id
                   WHERE s.slot_time_utc >= ? AND s.slot_time_utc < ?
                     AND i.base_load_json IS NOT NULL""",
                (day_start.isoformat(), day_end.isoformat()),
            ).fetchall()
        except sqlite3.Error as e:
            logger.warning("committed_load_forecast_by_slot query failed: %s", e)
            return {}
        finally:
            conn.close()

    arr_cache: dict[int, list] = {}
    # slot -> (run_dt, total, base, eligible)
    best: dict[str, tuple[datetime, float, float, bool]] = {}
    for slot_iso, slot_idx, run_id, dhw, space, base_json, run_at in rows:
        slot_dt = _parse_iso_utc(slot_iso)
        run_dt = _parse_iso_utc(run_at)
        if slot_dt is None or run_dt is None:
            continue
        arr = arr_cache.get(run_id)
        if arr is None:
            try:
                arr = json.loads(base_json or "[]")
            except (TypeError, ValueError):
                arr = []
            arr_cache[run_id] = arr
        try:
            idx = int(slot_idx)
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx >= len(arr):
            continue
        try:
            base = float(arr[idx])
        except (TypeError, ValueError):
            continue
        total = base + float(dhw or 0.0) + float(space or 0.0)
        eligible = run_dt <= slot_dt
        cur = best.get(slot_iso)
        if cur is None:
            best[slot_iso] = (run_dt, total, base, eligible)
            continue
        c_run, _c_t, _c_b, c_elig = cur
        if eligible and not c_elig:
            best[slot_iso] = (run_dt, total, base, True)
        elif eligible and c_elig:
            if run_dt > c_run:
                best[slot_iso] = (run_dt, total, base, True)
        elif (not eligible) and (not c_elig):
            if run_dt < c_run:
                best[slot_iso] = (run_dt, total, base, False)
    return {k: (v[1], v[2]) for k, v in best.items()}


def rebuild_load_error_log_for_date(day: date) -> int:
    """Persist per-slot committed-LOAD-forecast-vs-actual rows for ``day``.

    Joins the stitched committed forecast (:func:`committed_load_forecast_by_slot`)
    with the realised half-hour total-load roll-up. One row per slot that has a
    forecast and/or an actual; idempotent on ``slot_time_utc``. Returns rows
    written. Best-effort: the nightly cron swallows exceptions.
    """
    forecast = committed_load_forecast_by_slot(day)
    try:
        # Trapezoidal integration with the shared gap-guarded helper (same actual
        # path as PV/grid) — an outage can't smear a stale value across the gap.
        actual = _half_hourly_grid_kwh_for_day(day, "load_power_kw")
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("rebuild_load_error_log: actual roll-up failed for %s: %s", day, e)
        actual = {}

    def _z(s: str) -> str:
        dt = _parse_iso_utc(s)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else s

    f_by_z = {_z(k): v for k, v in forecast.items()}
    a_by_z = actual  # already Z-form
    built_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    written = 0
    with _lock:
        conn = get_connection()
        try:
            for slot_z in sorted(set(f_by_z) | set(a_by_z)):
                fv = f_by_z.get(slot_z)
                total = fv[0] if fv else None
                base = fv[1] if fv else None
                a = a_by_z.get(slot_z)
                err = (a - total) if (a is not None and total is not None) else None
                conn.execute(
                    """INSERT INTO load_error_log
                         (slot_time_utc, forecast_kwh, forecast_base_kwh, actual_kwh, error_kwh, built_at_utc)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(slot_time_utc) DO UPDATE SET
                         forecast_kwh=excluded.forecast_kwh,
                         forecast_base_kwh=excluded.forecast_base_kwh,
                         actual_kwh=excluded.actual_kwh,
                         error_kwh=excluded.error_kwh,
                         built_at_utc=excluded.built_at_utc""",
                    (slot_z, total, base, a, err, built_at),
                )
                written += 1
            conn.commit()
        except sqlite3.Error as e:
            logger.warning("rebuild_load_error_log write failed for %s: %s", day, e)
        finally:
            conn.close()
    return written


def backfill_load_error_log(start_day: date, end_day: date) -> dict[str, int]:
    """Rebuild load_error_log for every day in [start_day, end_day] (inclusive).

    Used for the one-time history backfill so the log is populated immediately
    rather than accruing one day per nightly cron run. Returns
    ``{"days": N, "rows": total_rows_written}``.
    """
    days = 0
    rows = 0
    d = start_day
    while d <= end_day:
        rows += rebuild_load_error_log_for_date(d)
        days += 1
        d += timedelta(days=1)
    return {"days": days, "rows": rows}


def get_load_error_log_range(start_utc_iso: str, end_utc_iso: str) -> list[dict[str, Any]]:
    """Per-slot forecast/actual/error rows in ``[start, end)`` for load calibration."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT slot_time_utc, forecast_kwh, forecast_base_kwh, actual_kwh, error_kwh
                   FROM load_error_log
                   WHERE slot_time_utc >= ? AND slot_time_utc < ?
                   ORDER BY slot_time_utc""",
                (start_utc_iso, end_utc_iso),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_load_error_log_for_date(day: date) -> list[dict[str, Any]]:
    """Persisted per-slot forecast/actual/error rows for ``day``."""
    ds = datetime(day.year, day.month, day.day, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    de = (datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return get_load_error_log_range(ds, de)


def upsert_export_opportunity(
    day: date, export_kwh: float, seg_pence: float, agile_pence: float
) -> None:
    """Persist a day's export opportunity cost (Agile − SEG). Idempotent on day.

    ``opportunity_pence`` = ``agile_pence − seg_pence`` (>0 = money left on the
    table by being on flat SEG instead of Outgoing Agile). Best-effort.
    """
    opp = round(agile_pence - seg_pence, 4)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO export_opportunity_log
                     (day, export_kwh, seg_pence, agile_pence, opportunity_pence, computed_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(day) DO UPDATE SET
                     export_kwh=excluded.export_kwh,
                     seg_pence=excluded.seg_pence,
                     agile_pence=excluded.agile_pence,
                     opportunity_pence=excluded.opportunity_pence,
                     computed_at_utc=excluded.computed_at_utc""",
                (day.isoformat(), round(export_kwh, 4), round(seg_pence, 4),
                 round(agile_pence, 4), opp, now),
            )
            conn.commit()
        except sqlite3.Error as e:
            logger.warning("upsert_export_opportunity write failed for %s: %s", day, e)
        finally:
            conn.close()


def get_export_opportunity(start_day: date, end_day: date) -> list[dict[str, Any]]:
    """Daily export-opportunity rows in ``[start_day, end_day]`` (inclusive)."""
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                """SELECT day, export_kwh, seg_pence, agile_pence, opportunity_pence
                   FROM export_opportunity_log
                   WHERE day >= ? AND day <= ?
                   ORDER BY day""",
                (start_day.isoformat(), end_day.isoformat()),
            ).fetchall()
        except sqlite3.Error as e:
            logger.warning("get_export_opportunity query failed: %s", e)
            return []
        finally:
            conn.close()
    return [
        {"day": r[0], "export_kwh": r[1], "seg_pence": r[2],
         "agile_pence": r[3], "opportunity_pence": r[4]}
        for r in rows
    ]


def get_pv_error_log_range(start_utc_iso: str, end_utc_iso: str) -> list[dict[str, Any]]:
    """Return per-slot forecast/actual rows in [start, end) (#486 bias loop)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT slot_time_utc, forecast_kwh, actual_kwh, ceiling_kwh
                   FROM pv_error_log
                   WHERE slot_time_utc >= ? AND slot_time_utc < ?
                   ORDER BY slot_time_utc""",
                (start_utc_iso, end_utc_iso),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_pv_error_log_for_date(day: date) -> list[dict[str, Any]]:
    """Return persisted per-slot forecast/actual/error rows for ``day`` (#462)."""
    day_start = datetime(day.year, day.month, day.day, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    day_end = (datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT slot_time_utc, forecast_kwh, actual_kwh, error_kwh, built_at_utc
                   FROM pv_error_log
                   WHERE slot_time_utc >= ? AND slot_time_utc < ?
                   ORDER BY slot_time_utc""",
                (day_start, day_end),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_lp_inputs(run_id: int) -> dict[str, Any] | None:
    """Return the inputs row for a run_id, or None if absent."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM lp_inputs_snapshot WHERE run_id = ?", (run_id,)
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def insert_lp_failure(
    *,
    run_at_utc: str,
    error_class: str,
    error_msg: str | None = None,
    plan_date: str | None = None,
    stacktrace: str | None = None,
    lp_inputs_run_id: int | None = None,
) -> int:
    """Append a row to lp_failure_log; return the new id.

    Called from optimizer.py on every LP infeasible / CBC failure / exception.
    Cheap (single INSERT); never raises — callers swallow on error so the
    LP fallback path can't trip on its own audit log.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT INTO lp_failure_log
                       (run_at_utc, plan_date, error_class, error_msg,
                        stacktrace, lp_inputs_run_id)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (run_at_utc, plan_date, error_class, error_msg, stacktrace,
                 lp_inputs_run_id),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()


def list_recent_lp_failures(limit: int = 10) -> list[dict[str, Any]]:
    """Return the N most recent LP failure rows, newest first.

    Used by the ``get_recent_lp_failures`` MCP tool so OpenClaw can answer
    'any LP problems lately?' without needing direct DB access.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM lp_failure_log ORDER BY run_at_utc DESC LIMIT ?",
                (int(limit),),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_actuation_health(failed_since_iso: str) -> dict[str, Any]:
    """Raw signals for the actuation-health alert (2026-06-14, after the ~41h
    Fox-upload wedge that nothing alerted on).

    * ``fox_upload_at`` — last SUCCESSFUL Fox V3 upload (``save_fox_schedule_state``
      only runs on success), so a stale value means uploads are failing/wedged.
    * ``tank_last_at`` — last tank action that actually RAN (``completed``,
      incl. the benign ``noop`` skip which still proves the reconciler is
      firing, or ``active``). Tank fires ~2×/day under dhw_policy, so a stale
      value is a robust "reconciler stopped actuating the tank" signal.
    * ``{tank,lwt}_failed_24h`` — Daikin rows the device REJECTED (``failed``
      status) since ``failed_since_iso``. LWT has no age signal — it's
      demand-gated and legitimately dormant in summer — so failures are its
      only meaningful actuation-health signal.

    ISO timestamps compare lexicographically (all 'YYYY-MM-DDTHH:MM:SS...').
    """
    out: dict[str, Any] = {
        "fox_upload_at": None, "tank_last_at": None,
        "tank_failed_24h": 0, "lwt_failed_24h": 0,
    }
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute(
                "SELECT uploaded_at FROM fox_schedule_state ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if r:
                out["fox_upload_at"] = r["uploaded_at"]
            r = conn.execute(
                "SELECT MAX(COALESCE(executed_at, created_at)) AS t FROM action_schedule "
                "WHERE device='daikin' AND action_type LIKE 'tank%' "
                "AND status IN ('completed', 'active')"
            ).fetchone()
            out["tank_last_at"] = r["t"] if r else None
            for dom, like in (("tank", "tank%"), ("lwt", "lwt%")):
                r = conn.execute(
                    "SELECT COUNT(*) AS n FROM action_schedule "
                    "WHERE device='daikin' AND action_type LIKE ? AND status='failed' "
                    "AND COALESCE(executed_at, created_at) >= ?",
                    (like, failed_since_iso),
                ).fetchone()
                out[f"{dom}_failed_24h"] = int(r["n"]) if r else 0
            return out
        finally:
            conn.close()


def find_run_for_time(when_utc: str) -> int | None:
    """Return the most recent optimizer_log.id whose run_at <= when_utc.

    Used by the History endpoint to pick which LP run's snapshot to display
    for a given past moment.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT id FROM optimizer_log
                   WHERE run_at <= ?
                   ORDER BY run_at DESC
                   LIMIT 1""",
                (when_utc,),
            )
            r = cur.fetchone()
            return int(r[0]) if r else None
        finally:
            conn.close()


def save_meteo_forecast_history(
    forecast_fetch_at_utc: str,
    rows: list[dict[str, Any]],
) -> None:
    """Legacy wrapper for persisting a canonical forecast fetch without marking it latest."""
    save_meteo_forecast_snapshot(
        forecast_fetch_at_utc,
        rows,
        mark_latest=False,
    )


def get_meteo_forecast_at(fetch_at_utc: str) -> list[dict[str, Any]]:
    """Return the forecast rows stored for a specific fetch timestamp."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT slot_time, temp_c, solar_w_m2, cloud_cover_pct, direct_pv_kw
                   FROM meteo_forecast_value
                   WHERE forecast_fetch_at_utc = ?
                   ORDER BY slot_time""",
                (fetch_at_utc,),
            )
            rows = [dict(r) for r in cur.fetchall()]
            if rows:
                return rows
            cur = conn.execute(
                """SELECT slot_time, temp_c, solar_w_m2, cloud_cover_pct
                   FROM meteo_forecast_history
                   WHERE forecast_fetch_at_utc = ?
                   ORDER BY slot_time""",
                (fetch_at_utc,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def upsert_pv_calibration_hourly(
    factors: dict[int, float],
    samples: dict[int, int],
    window_days: int,
) -> int:
    """Replace the ``pv_calibration_hourly`` table with the freshly-computed factors.

    Returns the number of rows written. Idempotent ``INSERT OR REPLACE`` per hour;
    hours not present in ``factors`` are left as-is (so a partial recompute doesn't
    wipe valid data for other hours).
    """
    if not factors:
        return 0
    from datetime import UTC as _UTC, datetime as _dt
    now = _dt.now(_UTC).isoformat()
    n = 0
    with _lock:
        conn = get_connection()
        try:
            for hour, factor in factors.items():
                conn.execute(
                    """INSERT OR REPLACE INTO pv_calibration_hourly
                       (hour_utc, factor, samples, window_days, computed_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (
                        int(hour),
                        float(factor),
                        int(samples.get(hour, 0)),
                        int(window_days),
                        now,
                    ),
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def get_pv_calibration_hourly() -> dict[int, float]:
    """Return cached per-hour-of-day calibration factors, or ``{}`` when empty."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT hour_utc, factor FROM pv_calibration_hourly"
            )
            return {int(r[0]): float(r[1]) for r in cur.fetchall()}
        finally:
            conn.close()


def upsert_pv_recent_bias(
    factors: dict[int, float],
    raw_ratios: dict[int, float],
    samples: dict[int, int],
    computed_at: str,
) -> int:
    """Replace the ``pv_recent_bias`` table with freshly-computed factors (#486)."""
    n = 0
    with _lock:
        conn = get_connection()
        try:
            conn.execute("DELETE FROM pv_recent_bias")
            for h, f in factors.items():
                conn.execute(
                    """INSERT OR REPLACE INTO pv_recent_bias
                       (hour_utc, factor, raw_ratio, samples, computed_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (int(h), float(f), float(raw_ratios.get(h, f)), int(samples.get(h, 0)), computed_at),
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def clear_pv_recent_bias() -> int:
    """Drop every persisted PV recent-bias factor; return how many were removed.

    Used when a refresh finds no usable samples (#762): leaving stale factors in
    force lets a bad correction outlive the data that produced it.
    """
    with _lock:
        conn = get_connection()
        try:
            n = conn.execute("DELETE FROM pv_recent_bias").rowcount
            conn.commit()
            return int(n or 0)
        finally:
            conn.close()


def get_latest_forecast_snapshot_meta() -> dict[str, Any] | None:
    """Metadata of the most recent canonical forecast fetch, or None.

    Returns ``{forecast_fetch_at_utc, source, model_name, model_version}``
    from the snapshot pointed at by ``meteo_forecast_latest_state``. Powers
    the cockpit's forecast-provenance chip (#542): after the Quartz sidecar
    migration the healthy value is ``model_name='quartz-open-site'``;
    anything else means the fetch degraded to a fallback.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT s.forecast_fetch_at_utc, s.source, s.model_name,
                          s.model_version
                   FROM meteo_forecast_snapshot s
                   JOIN meteo_forecast_latest_state ls
                     ON ls.forecast_fetch_at_utc = s.forecast_fetch_at_utc
                   WHERE ls.id = 1"""
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def get_pv_recent_bias() -> dict[int, float]:
    """Return cached per-hour adaptive PV bias factors, or ``{}`` when empty."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("SELECT hour_utc, factor FROM pv_recent_bias")
            return {int(r[0]): float(r[1]) for r in cur.fetchall()}
        finally:
            conn.close()


def upsert_load_recent_bias(
    biases: dict[int, float],
    raw_biases: dict[int, float],
    samples: dict[int, int],
    computed_at: str,
) -> int:
    """Replace the ``load_recent_bias`` table with freshly-computed per-local-hour
    additive corrections (Phase 2)."""
    n = 0
    with _lock:
        conn = get_connection()
        try:
            conn.execute("DELETE FROM load_recent_bias")
            for h, b in biases.items():
                conn.execute(
                    """INSERT OR REPLACE INTO load_recent_bias
                       (hour_local, bias_kwh, raw_bias_kwh, samples, computed_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (int(h), float(b), float(raw_biases.get(h, b)), int(samples.get(h, 0)), computed_at),
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def get_load_recent_bias() -> dict[int, float]:
    """Return cached per-LOCAL-hour additive load-bias corrections (kWh/slot), or
    ``{}`` when empty. The optimizer reads this only when LOAD_RECENT_BIAS_ENABLED."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("SELECT hour_local, bias_kwh FROM load_recent_bias")
            return {int(r[0]): float(r[1]) for r in cur.fetchall()}
        finally:
            conn.close()


def upsert_dhw_bucket_bias(
    factors: dict[int, float],
    raw_ratios: dict[int, float],
    samples: dict[int, int],
    computed_at: str,
    days: dict[int, int] | None = None,
) -> int:
    """Replace the ``dhw_bucket_bias`` table with freshly-computed per-bucket
    multiplicative factors."""
    n = 0
    with _lock:
        conn = get_connection()
        try:
            conn.execute("DELETE FROM dhw_bucket_bias")
            for b, f in factors.items():
                conn.execute(
                    """INSERT OR REPLACE INTO dhw_bucket_bias
                       (bucket_idx, factor, raw_ratio, samples, days, computed_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (int(b), float(f), float(raw_ratios.get(b, f)),
                     int(samples.get(b, 0)), int((days or {}).get(b, 0)), computed_at),
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def get_dhw_bucket_bias(max_age_days: int | None = None) -> dict[int, float]:
    """Return cached per-local-2h-bucket multiplicative DHW factors, or ``{}``
    when empty — or when ``max_age_days`` is given and the table is staler
    than that (a vacation / Daikin outage must not leave a fossil correction
    applying silently forever). The forecast applies them only when
    DHW_BUCKET_BIAS_ENABLED."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("SELECT bucket_idx, factor, computed_at FROM dhw_bucket_bias")
            rows = cur.fetchall()
        finally:
            conn.close()
    if not rows:
        return {}
    if max_age_days is not None:
        try:
            newest = max(str(r[2]) for r in rows)
            ts = datetime.fromisoformat(newest.replace("Z", "+00:00"))
            if datetime.now(UTC) - ts > timedelta(days=int(max_age_days)):
                return {}
        except (ValueError, TypeError):
            return {}
    return {int(r[0]): float(r[1]) for r in rows}


def upsert_pv_calibration_hourly_cloud(
    factors: dict[tuple[int, int], float],
    samples: dict[tuple[int, int], int],
    window_days: int,
) -> int:
    """Replace ``pv_calibration_hourly_cloud`` rows for the given (hour, bucket) pairs."""
    if not factors:
        return 0
    from datetime import UTC as _UTC, datetime as _dt
    now = _dt.now(_UTC).isoformat()
    n = 0
    with _lock:
        conn = get_connection()
        try:
            for (hour, bucket), factor in factors.items():
                conn.execute(
                    """INSERT OR REPLACE INTO pv_calibration_hourly_cloud
                       (hour_utc, cloud_bucket, factor, samples, window_days, computed_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        int(hour), int(bucket),
                        float(factor),
                        int(samples.get((hour, bucket), 0)),
                        int(window_days),
                        now,
                    ),
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def get_pv_calibration_hourly_cloud() -> dict[tuple[int, int], float]:
    """Return cached per-(hour, cloud-bucket) factors, or ``{}`` when empty.

    Bucket convention: 0=clear (0-25%), 1=partly (25-50%), 2=mostly (50-75%),
    3=overcast (75-100%). See PR #232 / pv_calibration_hourly_cloud schema.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT hour_utc, cloud_bucket, factor FROM pv_calibration_hourly_cloud"
            )
            return {(int(r[0]), int(r[1])): float(r[2]) for r in cur.fetchall()}
        finally:
            conn.close()


def upsert_pv_calibration_3d(
    factors: dict[tuple[int, int, int], float],
    samples: dict[tuple[int, int, int], int],
    window_days: int,
) -> int:
    """Replace pv_calibration_3d rows for the given (hour, cloud, elevation) cells.

    PR L3 (2026-05-24) — 3D table extends the 2D cloud table with a solar
    elevation dimension. Lookup chain in ``get_pv_calibration_factor_for``:
    3d → 2d → 1d → flat.
    """
    if not factors:
        return 0
    from datetime import UTC as _UTC
    from datetime import datetime as _dt
    now = _dt.now(_UTC).isoformat()
    n = 0
    with _lock:
        conn = get_connection()
        try:
            for (hour, cloud, elev), factor in factors.items():
                conn.execute(
                    """INSERT OR REPLACE INTO pv_calibration_3d
                       (hour_utc, cloud_bucket, elevation_bucket,
                        factor, samples, window_days, computed_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        int(hour), int(cloud), int(elev),
                        float(factor),
                        int(samples.get((hour, cloud, elev), 0)),
                        int(window_days),
                        now,
                    ),
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def get_pv_calibration_3d() -> dict[tuple[int, int, int], float]:
    """Return cached (hour, cloud_bucket, elevation_bucket) → factor map,
    or ``{}`` when empty. PR L3."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT hour_utc, cloud_bucket, elevation_bucket, factor
                   FROM pv_calibration_3d"""
            )
            return {
                (int(r[0]), int(r[1]), int(r[2])): float(r[3])
                for r in cur.fetchall()
            }
        finally:
            conn.close()


def upsert_forecast_skill_rows(rows: list[dict[str, Any]]) -> int:
    """Upsert daily per-hour forecast-skill rows.

    ``rows`` elements should contain:
    ``date_utc``, ``hour_of_day``, ``predicted_temp_c``, ``actual_temp_c``,
    ``predicted_pv_kwh``, ``actual_pv_kwh``, plus optional
    ``predicted_load_kwh`` / ``actual_load_kwh``.
    """
    if not rows:
        return 0
    built_at_utc = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    n = 0
    with _lock:
        conn = get_connection()
        try:
            for row in rows:
                conn.execute(
                    """INSERT OR REPLACE INTO forecast_skill_log
                       (date_utc, hour_of_day, predicted_temp_c, actual_temp_c,
                        predicted_pv_kwh, actual_pv_kwh,
                        predicted_load_kwh, actual_load_kwh, built_at_utc)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        str(row["date_utc"]),
                        int(row["hour_of_day"]),
                        row.get("predicted_temp_c"),
                        row.get("actual_temp_c"),
                        row.get("predicted_pv_kwh"),
                        row.get("actual_pv_kwh"),
                        row.get("predicted_load_kwh"),
                        row.get("actual_load_kwh"),
                        built_at_utc,
                    ),
                )
                n += 1
            conn.commit()
        finally:
            conn.close()
    return n


def rebuild_forecast_skill_log_for_date(date_utc: str) -> int:
    """Rebuild forecast-vs-actual skill rows for one UTC date.

    Prediction source: every canonical fetch (``meteo_forecast_snapshot``)
    strictly before each target hour, so the row reflects what the planner
    actually knew at the time. Successive same-hour fetches overwrite, so
    the *latest* prior fetch wins.

    Actuals:
    ``pv_realtime_history`` mean solar/load kW × 1h for PV/load, and mean
    ``daikin_telemetry.outdoor_temp_c`` (live source) for temperature.
    Predicted load is the latest LP run's per-slot expectation
    ``base_load + dhw + space`` summed across the hour.
    """
    from .weather import compute_pv_calibration_factor, forecast_pv_kw_from_row

    predicted_by_hour: dict[int, dict[str, float | None]] = {}
    actual_pv_by_hour: dict[int, float] = {}
    actual_load_by_hour: dict[int, float] = {}
    actual_temp_by_hour: dict[int, float] = {}
    predicted_load_by_hour: dict[int, float] = {}

    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT mv.forecast_fetch_at_utc, mv.slot_time, mv.temp_c, mv.solar_w_m2,
                          mv.cloud_cover_pct, mv.direct_pv_kw
                   FROM meteo_forecast_value mv
                   JOIN meteo_forecast_snapshot ms
                     ON ms.forecast_fetch_at_utc = mv.forecast_fetch_at_utc
                   WHERE substr(mv.slot_time, 1, 10) = ?
                   ORDER BY mv.slot_time ASC, mv.forecast_fetch_at_utc ASC""",
                (date_utc,),
            )
            history_rows = [dict(r) for r in cur.fetchall()]

            cur = conn.execute(
                """SELECT substr(captured_at, 12, 2) AS hour_utc,
                          AVG(solar_power_kw) AS avg_kw
                   FROM pv_realtime_history
                   WHERE substr(captured_at, 1, 10) = ?
                     AND solar_power_kw IS NOT NULL
                   GROUP BY hour_utc""",
                (date_utc,),
            )
            for row in cur.fetchall():
                actual_pv_by_hour[int(row["hour_utc"])] = float(row["avg_kw"] or 0.0)

            cur = conn.execute(
                """SELECT substr(captured_at, 12, 2) AS hour_utc,
                          AVG(load_power_kw) AS avg_kw
                   FROM pv_realtime_history
                   WHERE substr(captured_at, 1, 10) = ?
                     AND load_power_kw IS NOT NULL
                   GROUP BY hour_utc""",
                (date_utc,),
            )
            for row in cur.fetchall():
                actual_load_by_hour[int(row["hour_utc"])] = float(row["avg_kw"] or 0.0)

            cur = conn.execute(
                """SELECT CAST(strftime('%H', datetime(fetched_at, 'unixepoch')) AS INTEGER) AS hour_utc,
                          AVG(outdoor_temp_c) AS avg_temp_c
                   FROM daikin_telemetry
                   WHERE date(datetime(fetched_at, 'unixepoch')) = ?
                     AND source = 'live'
                     AND outdoor_temp_c IS NOT NULL
                   GROUP BY hour_utc""",
                (date_utc,),
            )
            for row in cur.fetchall():
                actual_temp_by_hour[int(row["hour_utc"])] = float(row["avg_temp_c"])

            cur = conn.execute(
                """
                SELECT s.slot_time_utc, s.slot_index, s.dhw_kwh, s.space_kwh, i.base_load_json
                  FROM lp_solution_snapshot s
                  JOIN lp_inputs_snapshot i ON i.run_id = s.run_id
                  JOIN (
                        SELECT slot_time_utc, MAX(run_id) AS max_run
                          FROM lp_solution_snapshot
                         WHERE substr(slot_time_utc, 1, 10) = ?
                         GROUP BY slot_time_utc
                       ) latest
                    ON latest.slot_time_utc = s.slot_time_utc
                   AND latest.max_run = s.run_id
                 ORDER BY s.slot_time_utc ASC
                """,
                (date_utc,),
            )
            load_rows = [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

    cal_cloud = get_pv_calibration_hourly_cloud()
    cal_hour = get_pv_calibration_hourly()
    cal_3d = get_pv_calibration_3d()
    flat_cal = compute_pv_calibration_factor() if not cal_cloud and not cal_hour else 1.0
    # #486 follow-up — the LP weather builder applies the adaptive recent-bias
    # factor ON TOP of the calibration chain (see the matching block in
    # ``weather.build_*``). The audit must measure the SAME forecast the
    # planner uses, or the skill log shows a phantom pre-correction residual —
    # the exact skew class the PR L3 comment above fixed for the 3D table.
    # Keep this gate identical to the weather-builder gate.
    recent_bias: dict[int, float] = {}
    if getattr(config, "PV_RECENT_BIAS_ENABLED", False):
        try:
            recent_bias = get_pv_recent_bias()
        except sqlite3.OperationalError:
            recent_bias = {}

    for row in history_rows:
        slot_time = str(row.get("slot_time") or "")
        fetch_at = str(row.get("forecast_fetch_at_utc") or "")
        if not slot_time or not fetch_at or fetch_at >= slot_time:
            continue
        try:
            hour_utc = int(slot_time[11:13])
        except ValueError:
            continue
        # PR L3 — reconstruct slot_utc so the 3D lookup chain fires for
        # the bias-audit path. Without this, ``forecast_skill_log`` would
        # report bias against the 2D-calibrated forecast while the LP
        # runs against the 3D-calibrated one — phantom skew in the audit.
        try:
            slot_utc_dt = datetime.fromisoformat(slot_time.replace("Z", "+00:00"))
            if slot_utc_dt.tzinfo is None:
                slot_utc_dt = slot_utc_dt.replace(tzinfo=UTC)
        except (ValueError, TypeError):
            slot_utc_dt = None
        cloud_raw = row.get("cloud_cover_pct")
        cloud_pct = float(cloud_raw) if cloud_raw is not None else 50.0
        rad_wm2 = float(row.get("solar_w_m2") or 0.0)
        predicted_by_hour[hour_utc] = {
            "predicted_temp_c": (
                float(row["temp_c"]) if row.get("temp_c") is not None else None
            ),
            "predicted_pv_kwh": forecast_pv_kw_from_row(
                hour_utc,
                rad_wm2,
                cloud_pct,
                direct_pv_kw=row.get("direct_pv_kw"),
                cloud_table=cal_cloud,
                hourly_table=cal_hour,
                flat=flat_cal,
                table_3d=cal_3d,
                slot_utc=slot_utc_dt,
            )
            * (recent_bias.get(hour_utc, 1.0) if recent_bias else 1.0),
        }

    for row in load_rows:
        try:
            base_loads = json.loads(row.get("base_load_json") or "[]")
            slot_index = int(row.get("slot_index") or 0)
            slot_time = str(row.get("slot_time_utc") or "")
            hour_utc = int(slot_time[11:13])
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if slot_index < 0 or slot_index >= len(base_loads):
            continue
        predicted_load_by_hour[hour_utc] = predicted_load_by_hour.get(hour_utc, 0.0) + (
            float(base_loads[slot_index])
            + float(row.get("dhw_kwh") or 0.0)
            + float(row.get("space_kwh") or 0.0)
        )

    out_rows: list[dict[str, Any]] = []
    for hour_utc in sorted(set(predicted_by_hour) | set(predicted_load_by_hour)):
        predicted = predicted_by_hour.get(hour_utc, {})
        actual_pv = actual_pv_by_hour.get(hour_utc)
        actual_load = actual_load_by_hour.get(hour_utc)
        actual_temp = actual_temp_by_hour.get(hour_utc)
        predicted_load = predicted_load_by_hour.get(hour_utc)
        if actual_pv is None and actual_temp is None and actual_load is None:
            continue
        out_rows.append(
            {
                "date_utc": date_utc,
                "hour_of_day": hour_utc,
                "predicted_temp_c": predicted.get("predicted_temp_c"),
                "actual_temp_c": actual_temp,
                "predicted_pv_kwh": predicted.get("predicted_pv_kwh"),
                "actual_pv_kwh": actual_pv,
                "predicted_load_kwh": predicted_load,
                "actual_load_kwh": actual_load,
            }
        )
    return upsert_forecast_skill_rows(out_rows)


def get_forecast_skill_rows(
    start_date_utc: str,
    end_date_utc: str,
) -> list[dict[str, Any]]:
    """Return forecast-skill rows in the inclusive UTC date range."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT date_utc, hour_of_day, predicted_temp_c, actual_temp_c,
                          predicted_pv_kwh, actual_pv_kwh,
                          predicted_load_kwh, actual_load_kwh, built_at_utc
                   FROM forecast_skill_log
                   WHERE date_utc >= ? AND date_utc <= ?
                   ORDER BY date_utc ASC, hour_of_day ASC""",
                (start_date_utc, end_date_utc),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_meteo_forecast_history_latest_before(when_utc: str) -> list[dict[str, Any]]:
    """Return all rows of the most recent forecast fetch strictly before ``when_utc``.

    Used by the Waze MPC forecast-revision trigger (Epic #73 — story #144) to
    compare a freshly-pulled forecast against the previous version. Returns
    ``[]`` when no prior fetch exists.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT forecast_fetch_at_utc
                   FROM meteo_forecast_snapshot
                   WHERE forecast_fetch_at_utc < ?
                   ORDER BY forecast_fetch_at_utc DESC
                   LIMIT 1""",
                (when_utc,),
            )
            row = cur.fetchone()
            if row and row[0]:
                cur = conn.execute(
                    """SELECT slot_time, temp_c, solar_w_m2, cloud_cover_pct, direct_pv_kw
                       FROM meteo_forecast_value
                       WHERE forecast_fetch_at_utc = ?
                       ORDER BY slot_time""",
                    (str(row[0]),),
                )
                rows = [dict(r) for r in cur.fetchall()]
                if rows:
                    return rows
            cur = conn.execute(
                """SELECT forecast_fetch_at_utc
                   FROM meteo_forecast_history
                   WHERE forecast_fetch_at_utc < ?
                   ORDER BY forecast_fetch_at_utc DESC
                   LIMIT 1""",
                (when_utc,),
            )
            row = cur.fetchone()
            if not row:
                return []
            prev_fetch_at = row[0]
            cur = conn.execute(
                """SELECT slot_time, temp_c, solar_w_m2, cloud_cover_pct
                   FROM meteo_forecast_history
                   WHERE forecast_fetch_at_utc = ?
                   ORDER BY slot_time""",
                (prev_fetch_at,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def prune_meteo_forecast_snapshots(max_age_days: int) -> tuple[int, int]:
    """Prune canonical forecast fetches and their slot rows as one unit.

    Returns ``(deleted_snapshots, deleted_values)``. We prune by fetch timestamp
    because the snapshot row is the source of truth; per-slot rows are just its
    normalized expansion for replay/query efficiency.
    """
    if max_age_days <= 0:
        return 0, 0
    from datetime import UTC as _UTC
    from datetime import datetime as _dt
    from datetime import timedelta as _td

    cutoff = (_dt.now(_UTC) - _td(days=max_age_days)).isoformat()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT forecast_fetch_at_utc
                   FROM meteo_forecast_snapshot
                   WHERE forecast_fetch_at_utc < ?""",
                (cutoff,),
            )
            old_fetches = [str(r[0]) for r in cur.fetchall() if r and r[0]]
            if not old_fetches:
                return 0, 0

            latest_fetch_at = _get_latest_meteo_forecast_fetch_at(conn)
            if latest_fetch_at and latest_fetch_at in old_fetches:
                conn.execute(
                    "UPDATE meteo_forecast_latest_state SET forecast_fetch_at_utc = NULL WHERE id = 1"
                )

            placeholders = ",".join("?" for _ in old_fetches)
            cur = conn.execute(
                f"""DELETE FROM meteo_forecast_value
                    WHERE forecast_fetch_at_utc IN ({placeholders})""",
                old_fetches,
            )
            deleted_values = int(cur.rowcount or 0)
            cur = conn.execute(
                f"""DELETE FROM meteo_forecast_snapshot
                    WHERE forecast_fetch_at_utc IN ({placeholders})""",
                old_fetches,
            )
            deleted_snapshots = int(cur.rowcount or 0)
            conn.commit()
            return deleted_snapshots, deleted_values
        finally:
            conn.close()


def log_config_change(
    key: str,
    value: str | None,
    op: str,
    actor: str | None = None,
) -> None:
    """Append one row to ``config_audit``.

    ``op`` is ``"set"`` or ``"delete"``. Called from
    ``runtime_settings.set_setting`` / ``delete_setting``.
    """
    ts = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO config_audit (key, value, op, actor, changed_at_utc)
                   VALUES (?, ?, ?, ?, ?)""",
                (key, value, op, actor, ts),
            )
            conn.commit()
        finally:
            conn.close()


def get_config_audit(key: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """Return recent config_audit rows, optionally filtered by key."""
    with _lock:
        conn = get_connection()
        try:
            if key is None:
                cur = conn.execute(
                    "SELECT * FROM config_audit ORDER BY changed_at_utc DESC LIMIT ?",
                    (limit,),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM config_audit WHERE key = ? ORDER BY changed_at_utc DESC LIMIT ?",
                    (key, limit),
                )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def prune_old_rows(
    table: str,
    timestamp_col: str,
    max_age_days: int,
    *,
    epoch_seconds: bool = False,
) -> int:
    """Delete rows from *table* older than *max_age_days*.

    Append-only tables (daikin_telemetry, meteo_forecast_history,
    meteo_forecast_snapshot/value, lp_solution_snapshot, lp_inputs_snapshot, config_audit) have no
    built-in purge policy. Without it they grow unbounded. This helper is
    called from :func:`prune_history_tables` on service startup + daily cron.

    ``epoch_seconds=True`` for tables that store timestamps as a REAL
    Unix epoch (daikin_telemetry.fetched_at). Everything else uses ISO
    strings, which compare lexicographically.
    Returns the number of rows deleted.
    """
    if max_age_days <= 0:
        return 0
    with _lock:
        conn = get_connection()
        try:
            if epoch_seconds:
                import time as _time
                cutoff: Any = _time.time() - max_age_days * 86400
            else:
                from datetime import UTC as _UTC
                from datetime import datetime as _dt
                from datetime import timedelta as _td
                cutoff = (_dt.now(_UTC) - _td(days=max_age_days)).isoformat()
            cur = conn.execute(
                f"DELETE FROM {table} WHERE {timestamp_col} < ?",
                (cutoff,),
            )
            conn.commit()
            return int(cur.rowcount or 0)
        finally:
            conn.close()


# Whitelist for the archive helpers below — the table/column names are
# interpolated into SQL, so only these known-safe sensor tables are allowed.
_ARCHIVABLE_TABLES: dict[str, set[str]] = {
    "room_temperature_history": {"captured_at"},
    "device_reading_log": {"received_at", "captured_at"},
}


def fetch_rows_older_than(table: str, ts_col: str, cutoff_iso: str) -> list[dict[str, Any]]:
    """Return full rows (as dicts) from a whitelisted sensor table whose
    ``ts_col`` is strictly before ``cutoff_iso`` — for archival before pruning."""
    if ts_col not in _ARCHIVABLE_TABLES.get(table, set()):
        raise ValueError(f"not archivable: {table}.{ts_col}")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                f"SELECT * FROM {table} WHERE {ts_col} < ? ORDER BY {ts_col}",
                (cutoff_iso,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def delete_rows_older_than(table: str, ts_col: str, cutoff_iso: str) -> int:
    """Delete rows from a whitelisted sensor table older than ``cutoff_iso``.
    Returns the row count. Paired with :func:`fetch_rows_older_than`."""
    if ts_col not in _ARCHIVABLE_TABLES.get(table, set()):
        raise ValueError(f"not archivable: {table}.{ts_col}")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(f"DELETE FROM {table} WHERE {ts_col} < ?", (cutoff_iso,))
            conn.commit()
            return int(cur.rowcount or 0)
        finally:
            conn.close()


def _floor_15min(ts_iso: str) -> str | None:
    """Floor an ISO timestamp to its 15-min bucket start (UTC, ``...:00Z``)."""
    try:
        dt = datetime.fromisoformat(str(ts_iso).replace("Z", "+00:00")).astimezone(UTC)
    except (ValueError, TypeError):
        return None
    dt = dt.replace(minute=(dt.minute // 15) * 15, second=0, microsecond=0)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def refresh_indoor_rollup_15min(lookback_days: int = 3) -> int:
    """Recompute the 15-min indoor rollup for the recent window and upsert it.

    Recomputes only the last ``lookback_days`` of buckets each run (cheap, and
    buckets finalise long before the raw's retention). Returns buckets written.
    """
    start = (datetime.now(UTC) - timedelta(days=max(1, lookback_days))).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT captured_at, room, temp_c FROM room_temperature_history "
                "WHERE captured_at >= ?",
                (start,),
            ).fetchall()
            agg: dict[tuple[str, str], list[float]] = {}
            for r in rows:
                b = _floor_15min(r["captured_at"])
                if b is None or r["temp_c"] is None:
                    continue
                agg.setdefault((b, r["room"] or "home"), []).append(float(r["temp_c"]))
            for (bucket, room), temps in agg.items():
                conn.execute(
                    """INSERT INTO room_temperature_rollup_15min
                         (bucket_utc, room, mean_c, min_c, max_c, n)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(bucket_utc, room) DO UPDATE SET
                         mean_c=excluded.mean_c, min_c=excluded.min_c,
                         max_c=excluded.max_c, n=excluded.n""",
                    (bucket, room, sum(temps) / len(temps), min(temps), max(temps), len(temps)),
                )
            conn.commit()
            return len(agg)
        finally:
            conn.close()


def get_indoor_rollup_15min(start_iso: str, end_iso: str, room: str | None = None) -> list[dict[str, Any]]:
    """WARM-tier 15-min indoor rollup rows in a range (viewer / long-term UI)."""
    with _lock:
        conn = get_connection()
        try:
            q = ("SELECT bucket_utc, room, mean_c, min_c, max_c, n "
                 "FROM room_temperature_rollup_15min WHERE bucket_utc >= ? AND bucket_utc < ?")
            args: list[Any] = [start_iso, end_iso]
            if room:
                q += " AND room = ?"
                args.append(room)
            q += " ORDER BY bucket_utc"
            return [dict(r) for r in conn.execute(q, args).fetchall()]
        finally:
            conn.close()


def prune_history_tables() -> dict[str, int]:
    """Run all configured retention policies in one pass.

    NB ``comfort_feedback`` (#833) is deliberately NOT pruned: it is a tiny,
    owner-authored table that the weekly proposals read across months.

    Returns per-table deletion counts. Called at app startup (best-effort,
    never fatal) and from a daily cron. Individual failures are logged at
    DEBUG and surface as ``-1`` in the result so the caller can tell which
    tables couldn't be pruned without breaking the rest.
    """
    from .config import config as _config

    policies = [
        ("daikin_telemetry", "fetched_at", _config.DAIKIN_TELEMETRY_RETENTION_DAYS, True),
        ("meteo_forecast_history", "forecast_fetch_at_utc", _config.METEO_FORECAST_HISTORY_RETENTION_DAYS, False),
        ("forecast_skill_log", "built_at_utc", _config.METEO_FORECAST_HISTORY_RETENTION_DAYS, False),
        ("pv_error_log", "slot_time_utc", _config.METEO_FORECAST_HISTORY_RETENTION_DAYS, False),
        # #923 — the peak-band margin reads up to 90 days of load_error_log; keep
        # at least that (tiny table: ~48 rows/day). Preset-based away exclusion
        # (lp_inputs_snapshot, 90 d) covers holidays older than the 30-day
        # daikin_telemetry flags.
        ("load_error_log", "slot_time_utc", max(90, _config.METEO_FORECAST_HISTORY_RETENTION_DAYS), False),
        ("lp_solution_snapshot", "slot_time_utc", _config.LP_SNAPSHOT_RETENTION_DAYS, False),
        ("lp_inputs_snapshot", "run_at_utc", _config.LP_SNAPSHOT_RETENTION_DAYS, False),
        ("config_audit", "changed_at_utc", _config.CONFIG_AUDIT_RETENTION_DAYS, False),
        # Dispatch + scenario tables ride on the same retention horizon as the
        # LP snapshots they reference (orphaned rows would have nothing useful
        # to point at anyway — the snapshot is the source of truth).
        ("dispatch_decisions", "created_at", _config.LP_SNAPSHOT_RETENTION_DAYS, False),
        ("scenario_solve_log", "solved_at", _config.LP_SNAPSHOT_RETENTION_DAYS, False),
        # Per-day-keyed warning acks (e.g. fox_scheduler_disabled_<date>) are
        # useless once the date rolls over; without this they grow unbounded.
        ("acknowledged_warnings", "acknowledged_at", _config.ACKNOWLEDGED_WARNINGS_RETENTION_DAYS, False),
        # #838 — per-slot LWT learning log (daily summaries are tiny, kept).
        ("lwt_learning_log", "slot_time_utc", _config.LWT_LEARNING_RETENTION_DAYS, False),
    ]
    results: dict[str, int] = {}
    try:
        deleted_snapshots, deleted_values = prune_meteo_forecast_snapshots(
            _config.METEO_FORECAST_HISTORY_RETENTION_DAYS
        )
        results["meteo_forecast_snapshot"] = deleted_snapshots
        results["meteo_forecast_value"] = deleted_values
    except Exception as e:
        logger.debug("prune meteo_forecast_snapshot/value failed: %s", e)
        results["meteo_forecast_snapshot"] = -1
        results["meteo_forecast_value"] = -1
    for table, col, days, epoch in policies:
        try:
            results[table] = prune_old_rows(table, col, days, epoch_seconds=epoch)
        except Exception as e:
            logger.debug("prune %s failed: %s", table, e)
            results[table] = -1
    return results


# ── Google Calendar publisher: idempotency state ───────────────────────────


def upsert_calendar_event(
    *,
    calendar_id: str,
    plan_date: str,
    slot_start_utc: str,
    slot_end_utc: str,
    tier: str,
    price_min: float,
    price_max: float,
    price_mean: float,
    google_event_id: str,
) -> None:
    """Idempotent upsert keyed on (calendar_id, slot_start_utc).

    Used by the Google Calendar publisher to remember which Google event ID
    corresponds to which Octopus slot, so subsequent re-publishes update the
    existing event rather than creating duplicates.
    """
    now_iso = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO calendar_events
                   (calendar_id, plan_date, slot_start_utc, slot_end_utc,
                    tier, price_min, price_max, price_mean, google_event_id,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(calendar_id, slot_start_utc) DO UPDATE SET
                     slot_end_utc=excluded.slot_end_utc,
                     plan_date=excluded.plan_date,
                     tier=excluded.tier,
                     price_min=excluded.price_min,
                     price_max=excluded.price_max,
                     price_mean=excluded.price_mean,
                     google_event_id=excluded.google_event_id,
                     updated_at=excluded.updated_at""",
                (
                    calendar_id, plan_date, slot_start_utc, slot_end_utc,
                    tier, price_min, price_max, price_mean, google_event_id,
                    now_iso, now_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def upsert_dispatch_decision(
    *,
    run_id: int,
    slot_time_utc: str,
    lp_kind: str,
    dispatched_kind: str,
    committed: bool,
    reason: str,
    scen_optimistic_exp_kwh: float | None = None,
    scen_nominal_exp_kwh: float | None = None,
    scen_pessimistic_exp_kwh: float | None = None,
    export_price_p_kwh: float | None = None,
    refill_price_p_kwh: float | None = None,
    economic_margin_p_kwh: float | None = None,
    outgoing_rate_percentile: float | None = None,
) -> None:
    """Persist one slot's dispatch decision for the audit trail.

    Idempotent on ``(run_id, slot_time_utc)``: re-runs of the same LP run for
    the same slot overwrite the row. Per-scenario export values are nullable
    so non-scenario triggers (drift, forecast_revision) can record decisions
    with only ``scen_nominal_exp_kwh`` populated.
    """
    now_iso = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO dispatch_decisions
                   (run_id, slot_time_utc, lp_kind, dispatched_kind, committed,
                    reason, scen_optimistic_exp_kwh, scen_nominal_exp_kwh,
                    scen_pessimistic_exp_kwh, export_price_p_kwh,
                    refill_price_p_kwh, economic_margin_p_kwh,
                    outgoing_rate_percentile, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(run_id, slot_time_utc) DO UPDATE SET
                     lp_kind=excluded.lp_kind,
                     dispatched_kind=excluded.dispatched_kind,
                     committed=excluded.committed,
                     reason=excluded.reason,
                     scen_optimistic_exp_kwh=excluded.scen_optimistic_exp_kwh,
                     scen_nominal_exp_kwh=excluded.scen_nominal_exp_kwh,
                     scen_pessimistic_exp_kwh=excluded.scen_pessimistic_exp_kwh,
                     export_price_p_kwh=excluded.export_price_p_kwh,
                     refill_price_p_kwh=excluded.refill_price_p_kwh,
                     economic_margin_p_kwh=excluded.economic_margin_p_kwh,
                     outgoing_rate_percentile=excluded.outgoing_rate_percentile,
                     created_at=excluded.created_at""",
                (
                    run_id, slot_time_utc, lp_kind, dispatched_kind,
                    1 if committed else 0, reason,
                    scen_optimistic_exp_kwh, scen_nominal_exp_kwh,
                    scen_pessimistic_exp_kwh, export_price_p_kwh,
                    refill_price_p_kwh, economic_margin_p_kwh,
                    outgoing_rate_percentile, now_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def get_dispatch_decisions(run_id: int) -> list[dict[str, Any]]:
    """All decision rows for one LP run, ordered by slot_time_utc."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT run_id, slot_time_utc, lp_kind, dispatched_kind, committed,
                          reason, scen_optimistic_exp_kwh, scen_nominal_exp_kwh,
                          scen_pessimistic_exp_kwh, export_price_p_kwh,
                          refill_price_p_kwh, economic_margin_p_kwh,
                          outgoing_rate_percentile, created_at
                   FROM dispatch_decisions
                   WHERE run_id = ?
                   ORDER BY slot_time_utc ASC""",
                (run_id,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_committed_peak_export_in_range(
    period_from_iso: str,
    period_to_iso: str,
) -> list[dict[str, Any]]:
    """Latest committed peak_export decision per slot in the UTC range.

    Slots can be re-decided across multiple LP runs (each plan re-solve writes a
    new row). For "what did we actually commit?" the most recent ``run_id`` per
    slot is the source of truth.

    Used by the daily-brief forecasted-export fallback: when telemetry export
    is 0 on a day the LP committed peak_export, surface the planned amount so
    the household sees an estimate flagged as forecasted instead of nothing.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT slot_time_utc, lp_kind, committed,
                          scen_pessimistic_exp_kwh, scen_nominal_exp_kwh, run_id
                   FROM dispatch_decisions
                   WHERE slot_time_utc >= ? AND slot_time_utc < ?
                     AND lp_kind = 'peak_export' AND committed = 1
                     AND run_id = (
                         SELECT MAX(run_id) FROM dispatch_decisions d2
                         WHERE d2.slot_time_utc = dispatch_decisions.slot_time_utc
                     )
                   ORDER BY slot_time_utc ASC""",
                (period_from_iso, period_to_iso),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def list_forgone_peak_export_for_day(date_iso: str) -> list[dict[str, Any]]:
    """Per-slot battery export the LP planned but the robustness filter blocked.

    For each local-day slot, picks the LATEST dispatch_decisions row (most
    recent run_id) where the LP itself chose ``lp_kind = 'peak_export'``
    (battery → grid arbitrage) but it did NOT ship as one — i.e. the
    scenario-LP filter (``filter_robust_peak_export``) judged the export unsafe
    under the pessimistic forecast. That is the only forgone revenue there is.

    The ``lp_kind`` filter is load-bearing. Without it the query matched any
    slot with ``export_kwh > 0``, and in the normal/guests presets the LP
    constrains ``exp <= pv_use`` — so ``export_kwh`` there is PV SURPLUS, which
    Fox V3 SelfUse exports passively and which already earns money. Every sunny
    day therefore reported a large phantom "forgone" loss. (Pre-PR-C fossil:
    this used to measure what the removed ``ENERGY_STRATEGY_MODE=strict_savings``
    policy declined to sell.)

    ``date_iso`` is a local-calendar-day string (``YYYY-MM-DD``); the helper
    converts to a half-open UTC slot range matching the LP's slot grid.
    """
    # Convert local day to UTC range. The slot_time_utc strings in
    # dispatch_decisions are ISO with +00:00 — a local-date filter via
    # `substr(..., 1, 10) = date_iso` would mis-classify slots near the
    # DST/midnight boundary. Use a half-open UTC window instead.
    from datetime import datetime as _dt, date as _date, time as _time, timedelta as _td
    from zoneinfo import ZoneInfo
    try:
        d = _date.fromisoformat(date_iso)
    except ValueError:
        return []
    tz = ZoneInfo(config.BULLETPROOF_TIMEZONE)
    local_start = _dt.combine(d, _time.min, tzinfo=tz)
    local_end = local_start + _td(days=1)
    utc_start = local_start.astimezone(UTC).isoformat()
    utc_end = local_end.astimezone(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT dd.slot_time_utc,
                          ls.export_kwh,
                          dd.export_price_p_kwh,
                          dd.dispatched_kind,
                          dd.reason
                   FROM dispatch_decisions dd
                   JOIN lp_solution_snapshot ls
                     ON ls.run_id = dd.run_id
                    AND ls.slot_time_utc = dd.slot_time_utc
                   WHERE dd.slot_time_utc >= ? AND dd.slot_time_utc < ?
                     AND ls.export_kwh > 0
                     AND dd.lp_kind = 'peak_export'
                     AND dd.dispatched_kind != 'peak_export'
                     AND dd.run_id = (
                         SELECT MAX(run_id) FROM dispatch_decisions d2
                         WHERE d2.slot_time_utc = dd.slot_time_utc
                     )
                   ORDER BY dd.slot_time_utc ASC""",
                (utc_start, utc_end),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def update_execution_log_metered(
    slot_start_utc: str,
    consumption_kwh: float,
) -> bool:
    """Rewrite (or synthesise) an ``execution_log`` row with metered consumption.

    The heartbeat writes rows with ``source="estimated"`` based on a single
    ``Fox.load_power`` sample × 0.5 h — fast enough for the live cockpit but
    too noisy for the daily-brief PnL (one heavy appliance running mid-slot
    skews the slot's apparent consumption by ~75 %). The nightly consumption
    backfill job replaces those estimates with the actual half-hourly meter
    reading from Octopus, recomputing all four cost columns from the prices
    that were already locked in at write time.

    ``slot_start_utc`` is the half-hour-aligned slot start as written by
    Octopus (no microseconds). The heartbeat row's ``timestamp`` is at full
    microsecond precision wherever the heartbeat happened to fire within the
    slot, so we match on the **half-hour bucket** rather than exact equality.

    **Missing-heartbeat fallback (issue #199):** if no heartbeat row exists
    in the bucket (service was down, restart spanned the slot, etc.), this
    inserts a synthetic row tagged ``source="metered_synthetic"`` provided
    we can resolve an ``agile_rates`` row covering the slot. SVT and fixed
    shadow prices come from the same helpers the heartbeat uses. Without
    the synthetic insert the night-brief PnL silently under-reports cost
    by exactly the missing slots' contribution.

    Returns True on either an UPDATE of an existing heartbeat row or an
    INSERT of a synthetic one. Returns False only when the slot has neither
    a heartbeat row nor a published ``agile_rates`` price (truly no data).
    Idempotent on re-run.
    """
    # Normalise the input to a half-hour boundary, then build a [start, end)
    # window the heartbeat row's microsecond-precision timestamp falls within.
    try:
        slot_dt = datetime.fromisoformat(slot_start_utc.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return False
    slot_start_iso = slot_dt.replace(microsecond=0).isoformat()
    slot_end_iso = (slot_dt + timedelta(minutes=30)).replace(microsecond=0).isoformat()
    kwh = float(consumption_kwh)

    with _lock:
        conn = get_connection()
        try:
            # Issue #306 follow-up: SELECT all rows in the slot window, not just
            # the first. The legacy LIMIT 1 left straggler heartbeat rows (e.g.
            # at 01:35:50 within a 01:30 slot) intact, double-counting in any
            # SUM-over-execution_log path. Updating one + deleting the rest
            # leaves exactly one canonical metered row per slot.
            cur = conn.execute(
                """SELECT id, agile_price_pence, svt_shadow_price_pence,
                          fixed_shadow_price_pence, source
                   FROM execution_log
                   WHERE timestamp >= ? AND timestamp < ?
                   ORDER BY timestamp ASC""",
                (slot_start_iso, slot_end_iso),
            )
            rows = cur.fetchall()
            if rows:
                primary = rows[0]
                stragglers = rows[1:]
                agile = float(primary["agile_price_pence"] or 0.0)
                svt = float(primary["svt_shadow_price_pence"] or 0.0)
                fixed = float(primary["fixed_shadow_price_pence"] or 0.0)
                # Preserve 'metered_synthetic' lineage across idempotent re-runs;
                # heartbeat-overlay rows otherwise become 'metered'.
                next_source = (
                    "metered_synthetic"
                    if primary["source"] == "metered_synthetic"
                    else "metered"
                )
                conn.execute(
                    """UPDATE execution_log SET
                           consumption_kwh = ?,
                           cost_realised_pence = ?,
                           cost_svt_shadow_pence = ?,
                           cost_fixed_shadow_pence = ?,
                           delta_vs_svt_pence = ?,
                           delta_vs_fixed_pence = ?,
                           source = ?
                       WHERE id = ?""",
                    (
                        kwh,
                        kwh * agile,
                        kwh * svt,
                        kwh * fixed,
                        kwh * (svt - agile),
                        kwh * (fixed - agile),
                        next_source,
                        int(primary["id"]),
                    ),
                )
                if stragglers:
                    placeholders = ",".join("?" for _ in stragglers)
                    conn.execute(
                        f"DELETE FROM execution_log WHERE id IN ({placeholders})",
                        tuple(int(r["id"]) for r in stragglers),
                    )
                    logger.debug(
                        "consumption_backfill: deduped %d straggler row(s) for slot %s",
                        len(stragglers), slot_start_iso,
                    )
                conn.commit()
                return True

            # No heartbeat row in this bucket — synthesise one so the night
            # brief's PnL is complete. Look up the Agile rate first; if no
            # tariff slot covers this timestamp we genuinely have no price
            # data and bail.
            from .config import config as _config
            tariff = (_config.OCTOPUS_TARIFF_CODE or "").strip()
            if not tariff:
                return False
            # agile_rates stores timestamps with the 'Z' suffix (see
            # get_rates_for_period); normalise our slot start to match so the
            # lexicographic compare works.
            slot_start_z = slot_dt.replace(microsecond=0).isoformat().replace(
                "+00:00", "Z"
            )
            rate_cur = conn.execute(
                """SELECT value_inc_vat
                   FROM agile_rates
                   WHERE tariff_code = ?
                     AND valid_from <= ?
                     AND valid_to > ?
                   ORDER BY valid_from DESC
                   LIMIT 1""",
                (tariff, slot_start_z, slot_start_z),
            )
            rate_row = rate_cur.fetchone()
            if not rate_row:
                return False
            agile = float(rate_row["value_inc_vat"])
            from .analytics.shadow_pricing import (
                fixed_shadow_rate_pence,
                svt_rate_pence,
            )
            svt = svt_rate_pence()
            fixed = fixed_shadow_rate_pence()
            conn.execute(
                """INSERT INTO execution_log
                   (timestamp, consumption_kwh, agile_price_pence,
                    svt_shadow_price_pence, fixed_shadow_price_pence,
                    cost_realised_pence, cost_svt_shadow_pence,
                    cost_fixed_shadow_pence, delta_vs_svt_pence,
                    delta_vs_fixed_pence, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'metered_synthetic')""",
                (
                    slot_start_iso, kwh, agile, svt, fixed,
                    kwh * agile, kwh * svt, kwh * fixed,
                    kwh * (svt - agile), kwh * (fixed - agile),
                ),
            )
            conn.commit()
            return True
        finally:
            conn.close()


def find_latest_optimizer_run_id() -> int | None:
    """Return the id of the most recent ``optimizer_log`` row, or None.

    Helper used by the API/MCP layer when callers ask for the "latest" run
    rather than naming a specific run_id.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT id FROM optimizer_log ORDER BY run_at DESC LIMIT 1"
            )
            r = cur.fetchone()
            return int(r[0]) if r else None
        finally:
            conn.close()


def upsert_scenario_solve_log(
    *,
    batch_id: int,
    nominal_run_id: int,
    scenario_kind: str,
    lp_status: str,
    objective_pence: float | None,
    perturbation_temp_delta_c: float,
    perturbation_load_factor: float,
    perturbation_pv_factor: float = 1.0,
    peak_export_slot_count: int | None = None,
    duration_ms: int | None = None,
    error: str | None = None,
) -> None:
    """Persist one scenario's solve summary.

    Idempotent on ``(batch_id, scenario_kind)``: re-runs of the same batch
    overwrite. ``batch_id`` is conventionally equal to ``nominal_run_id`` —
    every successful 3-pass solve logs three rows sharing those two ids.
    Look up by ``batch_id`` to retrieve the full batch.
    """
    now_iso = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO scenario_solve_log
                   (batch_id, nominal_run_id, scenario_kind, lp_status,
                    objective_pence, perturbation_temp_delta_c,
                    perturbation_load_factor, perturbation_pv_factor,
                    peak_export_slot_count, duration_ms, error, solved_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(batch_id, scenario_kind) DO UPDATE SET
                     nominal_run_id=excluded.nominal_run_id,
                     lp_status=excluded.lp_status,
                     objective_pence=excluded.objective_pence,
                     perturbation_temp_delta_c=excluded.perturbation_temp_delta_c,
                     perturbation_load_factor=excluded.perturbation_load_factor,
                     perturbation_pv_factor=excluded.perturbation_pv_factor,
                     peak_export_slot_count=excluded.peak_export_slot_count,
                     duration_ms=excluded.duration_ms,
                     error=excluded.error,
                     solved_at=excluded.solved_at""",
                (
                    batch_id, nominal_run_id, scenario_kind, lp_status,
                    objective_pence, perturbation_temp_delta_c,
                    perturbation_load_factor, perturbation_pv_factor,
                    peak_export_slot_count, duration_ms, error, now_iso,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def get_scenario_solve_batch(batch_id: int) -> list[dict[str, Any]]:
    """All scenarios in one batch, ordered optimistic → nominal → pessimistic."""
    order = "CASE scenario_kind WHEN 'optimistic' THEN 0 WHEN 'nominal' THEN 1 WHEN 'pessimistic' THEN 2 ELSE 3 END"
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                f"""SELECT batch_id, nominal_run_id, scenario_kind, lp_status,
                          objective_pence, perturbation_temp_delta_c,
                          perturbation_load_factor, peak_export_slot_count,
                          duration_ms, error, solved_at
                   FROM scenario_solve_log
                   WHERE batch_id = ?
                   ORDER BY {order}""",
                (batch_id,),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Smart appliance scheduling — DAL (V16)
# ---------------------------------------------------------------------------

_APPLIANCE_UPDATABLE_FIELDS = {
    "name", "device_type", "default_duration_minutes",
    "deadline_local_time", "typical_kw", "enabled",
}

_APPLIANCE_JOB_UPDATABLE_FIELDS = {
    "status", "planned_start_utc", "planned_end_utc",
    "avg_price_pence", "actual_start_utc", "error_msg",
    "last_replan_at_utc", "duration_minutes", "deadline_utc",
    "completed_at_utc",
    "energy_start_wh",
    "actual_kwh",
}


def add_appliance(
    *,
    vendor: str,
    vendor_device_id: str,
    name: str,
    device_type: str,
    default_duration_minutes: int = 120,
    deadline_local_time: str = "07:00",
    typical_kw: float = 0.5,
    enabled: bool = True,
) -> int:
    """Insert a managed appliance row. Returns the new id.

    Idempotent on (vendor, vendor_device_id) — re-inserting the same device
    raises sqlite3.IntegrityError so the caller can decide between update
    or "already registered".
    """
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT INTO appliances
                   (vendor, vendor_device_id, name, device_type,
                    default_duration_minutes, deadline_local_time, typical_kw,
                    enabled, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (vendor, vendor_device_id, name, device_type,
                 int(default_duration_minutes), deadline_local_time,
                 float(typical_kw), 1 if enabled else 0, now),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def list_appliances(*, enabled_only: bool = False) -> list[dict[str, Any]]:
    """Return all appliances ordered by id ASC."""
    with _lock:
        conn = get_connection()
        try:
            sql = "SELECT * FROM appliances"
            if enabled_only:
                sql += " WHERE enabled = 1"
            sql += " ORDER BY id ASC"
            cur = conn.execute(sql)
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_appliance(appliance_id: int) -> dict[str, Any] | None:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM appliances WHERE id = ?", (appliance_id,)
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def appliance_learned_typical_kw(
    appliance_id: int, *, lookback_n: int = 10, min_samples: int = 3
) -> tuple[float, int] | None:
    """Rolling-mean power (kW) learned from measured cycle energy (#222).

    From the most recent ``lookback_n`` completed jobs with a real
    ``actual_kwh`` (SmartThings energy counter, #235), per-job
    ``kW = actual_kwh / (duration_minutes/60)``. Returns ``(mean_kw,
    n_samples)`` once ``n >= min_samples``, else ``None`` so the caller falls
    back to the static registration ``typical_kw``.
    """
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                """SELECT actual_kwh, duration_minutes FROM appliance_jobs
                   WHERE appliance_id = ? AND status = 'completed'
                     AND actual_kwh IS NOT NULL AND actual_kwh > 0
                     AND duration_minutes IS NOT NULL AND duration_minutes > 0
                   ORDER BY id DESC LIMIT ?""",
                (int(appliance_id), max(1, int(lookback_n))),
            ).fetchall()
        finally:
            conn.close()
    kws: list[float] = []
    for r in rows:
        try:
            a = float(r["actual_kwh"])
            d = float(r["duration_minutes"])
            if a > 0 and d > 0:
                kws.append(a / (d / 60.0))
        except (TypeError, ValueError, KeyError):
            continue
    if len(kws) < int(min_samples):
        return None
    return (round(sum(kws) / len(kws), 4), len(kws))


def update_appliance(appliance_id: int, **fields: Any) -> bool:
    """Update one or more fields on an appliance. Returns True if a row was
    updated. Silently ignores keys not in :data:`_APPLIANCE_UPDATABLE_FIELDS`."""
    sets = []
    vals: list[Any] = []
    for k, v in fields.items():
        if k not in _APPLIANCE_UPDATABLE_FIELDS:
            continue
        sets.append(f"{k} = ?")
        if k == "enabled":
            vals.append(1 if v else 0)
        elif k == "default_duration_minutes":
            vals.append(int(v))
        elif k == "typical_kw":
            vals.append(float(v))
        else:
            vals.append(v)
    if not sets:
        return False
    vals.append(appliance_id)
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                f"UPDATE appliances SET {', '.join(sets)} WHERE id = ?", vals
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def set_appliance_rearm_block(appliance_id: int, blocked: bool) -> None:
    """Set/clear the re-arm latch (see the ``rearm_block_until_off`` migration).

    True after a cycle reaches a terminal state with Smart Control still on;
    cleared the moment Smart Control is observed off, so a fresh off→on manual
    arm is required before the appliance runs the same load again.
    """
    with _lock:
        conn = get_connection()
        try:
            if blocked:
                # NEW episode (no since-stamp yet): drop observations from any
                # previous episode so a stale `off` can't count as the observed off.
                conn.execute(
                    "UPDATE appliances SET last_switch_value = NULL, last_switch_ts = NULL, "
                    "switch_on_ts = NULL, switch_on_observed_at = NULL, remote_cand_ts = NULL, "
                    "remote_cand_observed_at = NULL "
                    "WHERE id = ? AND rearm_blocked_since IS NULL",
                    (appliance_id,),
                )
                # Keep the ORIGINAL since-stamp if already blocked (episode start).
                conn.execute(
                    "UPDATE appliances SET rearm_block_until_off = 1, "
                    "rearm_blocked_since = COALESCE(rearm_blocked_since, ?) WHERE id = ?",
                    (datetime.now(UTC).isoformat(), appliance_id),
                )
            else:
                conn.execute(
                    "UPDATE appliances SET rearm_block_until_off = 0, "
                    "rearm_blocked_since = NULL, switch_on_ts = NULL, "
                    "switch_on_observed_at = NULL, remote_cand_ts = NULL, "
                    "remote_cand_observed_at = NULL WHERE id = ?",
                    (appliance_id,),
                )
            conn.commit()
        finally:
            conn.close()


_ARM_OBS_COLS = (
    "last_switch_value", "last_switch_ts", "switch_on_ts", "switch_on_observed_at",
    "last_remote_ts", "remote_cand_ts", "remote_cand_observed_at", "last_remote_mode",
)


def get_appliance_arm_obs(appliance_id: int) -> dict[str, Any]:
    """HEM-observed arm-signal state for an appliance (all keys, None if unset)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                f"SELECT {', '.join(_ARM_OBS_COLS)} FROM appliances WHERE id = ?",
                (appliance_id,),
            )
            r = cur.fetchone()
            return {c: (r[i] if r else None) for i, c in enumerate(_ARM_OBS_COLS)}
        finally:
            conn.close()


def set_appliance_arm_obs(appliance_id: int, **fields: Any) -> None:
    keys = [k for k in fields if k in _ARM_OBS_COLS]
    if not keys:
        return
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                f"UPDATE appliances SET {', '.join(k + ' = ?' for k in keys)} WHERE id = ?",
                [fields[k] for k in keys] + [appliance_id],
            )
            conn.commit()
        finally:
            conn.close()


def get_appliance_rearm_blocked_since(appliance_id: int) -> str | None:
    """UTC ISO of when the re-arm latch was set (None when not blocked / legacy row)."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT rearm_block_until_off, rearm_blocked_since FROM appliances WHERE id = ?",
                (appliance_id,),
            )
            r = cur.fetchone()
            if not r or not r[0]:
                return None
            return r[1]
        finally:
            conn.close()


def is_appliance_rearm_blocked(appliance_id: int) -> bool:
    """True when the appliance must see a fresh off→on toggle before re-arming."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT rearm_block_until_off FROM appliances WHERE id = ?",
                (appliance_id,),
            )
            r = cur.fetchone()
            return bool(r[0]) if r else False
        finally:
            conn.close()


def delete_appliance(appliance_id: int) -> bool:
    with _lock:
        conn = get_connection()
        try:
            # Cascade: drop any existing jobs first so the FK doesn't bite.
            conn.execute(
                "DELETE FROM appliance_jobs WHERE appliance_id = ?",
                (appliance_id,),
            )
            cur = conn.execute(
                "DELETE FROM appliances WHERE id = ?", (appliance_id,)
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def get_active_appliance_job(appliance_id: int) -> dict[str, Any] | None:
    """Return the row in status ('scheduled', 'running') for this appliance,
    or None. The partial unique index guarantees at most one such row."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT * FROM appliance_jobs
                   WHERE appliance_id = ? AND status IN ('scheduled', 'running')
                   LIMIT 1""",
                (appliance_id,),
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def create_appliance_job(
    *,
    appliance_id: int,
    armed_at_utc: str,
    deadline_utc: str,
    duration_minutes: int,
    planned_start_utc: str,
    planned_end_utc: str,
    avg_price_pence: float | None = None,
    last_replan_at_utc: str | None = None,
    status: str = "scheduled",
) -> int:
    now = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT INTO appliance_jobs
                   (appliance_id, status, armed_at_utc, deadline_utc,
                    duration_minutes, planned_start_utc, planned_end_utc,
                    avg_price_pence, last_replan_at_utc, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    appliance_id, status, armed_at_utc, deadline_utc,
                    int(duration_minutes), planned_start_utc, planned_end_utc,
                    avg_price_pence,
                    last_replan_at_utc or armed_at_utc, now, now,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def get_appliance_job(job_id: int) -> dict[str, Any] | None:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM appliance_jobs WHERE id = ?", (job_id,)
            )
            r = cur.fetchone()
            return dict(r) if r else None
        finally:
            conn.close()


def update_appliance_job(job_id: int, **fields: Any) -> bool:
    """Update one or more mutable fields on an appliance job. ``updated_at``
    is set automatically. Returns True if a row was updated."""
    sets = ["updated_at = ?"]
    vals: list[Any] = [datetime.now(UTC).isoformat()]
    for k, v in fields.items():
        if k not in _APPLIANCE_JOB_UPDATABLE_FIELDS:
            continue
        sets.append(f"{k} = ?")
        if k in ("duration_minutes",):
            vals.append(int(v) if v is not None else None)
        elif k == "avg_price_pence":
            vals.append(float(v) if v is not None else None)
        else:
            vals.append(v)
    vals.append(job_id)
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                f"UPDATE appliance_jobs SET {', '.join(sets)} WHERE id = ?",
                vals,
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def get_appliance_jobs(
    *,
    from_utc: str | None = None,
    to_utc: str | None = None,
    status: str | None = None,
    appliance_id: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Query appliance_jobs by status/window. ``from_utc`` and ``to_utc`` bound
    ``planned_start_utc`` (inclusive lower, exclusive upper). Sorted descending
    by planned_start_utc so the most recent / next-up are first."""
    where: list[str] = []
    vals: list[Any] = []
    if status is not None:
        where.append("status = ?")
        vals.append(status)
    if appliance_id is not None:
        where.append("appliance_id = ?")
        vals.append(int(appliance_id))
    if from_utc is not None:
        where.append("planned_start_utc >= ?")
        vals.append(from_utc)
    if to_utc is not None:
        where.append("planned_start_utc < ?")
        vals.append(to_utc)
    sql = "SELECT * FROM appliance_jobs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY planned_start_utc DESC LIMIT ?"
    vals.append(int(limit))
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(sql, vals)
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


def get_active_appliance_jobs_overlapping(
    *, from_utc: str, to_utc: str
) -> list[dict[str, Any]]:
    """Return rows in status ('scheduled', 'running') whose
    [planned_start_utc, planned_end_utc] overlaps [from_utc, to_utc).

    Used by the LP residual-load profile to bump load on slots covered by
    armed sessions.
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT j.*, a.typical_kw AS appliance_typical_kw
                   FROM appliance_jobs j
                   JOIN appliances a ON a.id = j.appliance_id
                   WHERE j.status IN ('scheduled', 'running')
                     AND j.planned_start_utc < ?
                     AND j.planned_end_utc > ?
                   ORDER BY j.planned_start_utc""",
                (to_utc, from_utc),
            )
            return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Daikin LWT → kW calibration (replaces hardcoded _KW_PER_DEGC_LWT in physics)
# ---------------------------------------------------------------------------

def get_daikin_lwt_kw_calibration() -> dict[str, Any] | None:
    """Return the latest Daikin LWT→kW calibration row, or ``None`` when empty.

    Loader keeps this cheap so :func:`src.physics.get_kw_per_degc_lwt` can call
    it on every LP slot evaluation without DB pressure (single-row table,
    primary-key seek, < 0.1 ms).
    """
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT id, k_per_degc, samples, window_days,
                          rmse_kwh, bias_kwh, computed_at
                   FROM daikin_lwt_kw_calibration WHERE id = 1"""
            )
            row = cur.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def upsert_daikin_lwt_kw_calibration(
    *,
    k_per_degc: float,
    samples: int,
    window_days: int,
    rmse_kwh: float | None = None,
    bias_kwh: float | None = None,
) -> None:
    """Replace the single row in ``daikin_lwt_kw_calibration``."""
    from datetime import UTC as _UTC, datetime as _dt
    now = _dt.now(_UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO daikin_lwt_kw_calibration
                   (id, k_per_degc, samples, window_days,
                    rmse_kwh, bias_kwh, computed_at)
                   VALUES (1, ?, ?, ?, ?, ?, ?)""",
                (
                    float(k_per_degc),
                    int(samples),
                    int(window_days),
                    float(rmse_kwh) if rmse_kwh is not None else None,
                    float(bias_kwh) if bias_kwh is not None else None,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def compute_daikin_lwt_kw_calibration(
    *,
    window_days: int = 30,
    min_samples: int = 7,
) -> dict[str, Any]:
    """Regress observed kwh_heating against Σ max(0, LWT(t_out) − 18) · Δt.

    For each day in the rolling window, joins ``daikin_consumption_daily``
    (kwh_heating, source-of-truth post-Phase-A backfill) with the per-hour
    outdoor-temperature series from ``meteo_forecast_value`` (most-recent
    snapshot covering each UTC hour of that day). The LWT curve in
    :func:`src.physics.get_lwt_base_c` converts each hourly outdoor temp into
    an LWT; the daily integrand ``X_day = Σ_h max(0, LWT_h − 18)`` (one-hour
    slots, so units are °C·h) regresses linearly against ``y_day = kwh_heating``.

    Least squares through the origin: ``k = Σ(X · y) / Σ(X²)`` — the LP's
    space-heating constraint is also through-origin (zero LWT delta → zero
    draw), so a fitted intercept would not be physically meaningful.

    Returns a status dict so the caller (cron) can log how the recompute went.
    Skips silently (status='skipped' with a reason) on missing data; never
    raises. The caller decides whether to upsert based on ``status == 'ok'``.
    """
    from datetime import UTC as _UTC, datetime as _dt, date as _date, timedelta as _td
    from .physics import get_lwt_base_c

    end_day = _date.today() - _td(days=1)  # yesterday — today's heating row is incomplete
    start_day = end_day - _td(days=window_days - 1)

    # Pull observed kwh_heating per day in window. Skip rows lacking heating
    # data (kwh_heating IS NULL or 0 with kwh_total > 0 — usually a backfill
    # gap; not a real "no heating today" signal).
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT date, kwh_heating, kwh_total
                   FROM daikin_consumption_daily
                   WHERE date BETWEEN ? AND ?
                     AND kwh_heating IS NOT NULL""",
                (start_day.isoformat(), end_day.isoformat()),
            )
            obs_rows = cur.fetchall()
        finally:
            conn.close()

    if not obs_rows:
        return {
            "status": "skipped",
            "reason": "no daikin_consumption_daily rows in window",
            "window_days": window_days,
            "samples": 0,
        }

    # Per-day outdoor integral. For each historical day we want the freshest
    # value per slot_time across BOTH meteo tables:
    #   - meteo_forecast_value retains ~7 days (current canonical lookups)
    #   - meteo_forecast_history retains ≥ 14 days (long-term audit)
    # UNIONing them lets the rolling window go beyond _value's pruning cutoff.
    # The MAX-fetched-value-per-slot subquery (correlated on slot_time, NOT on
    # the day-of-slot) is what makes the outer query yield ALL covered slots
    # of the day — earlier versions correlated on the day, which collapsed
    # to whichever single snapshot had the latest fetch with any slot in
    # that day, dropping coverage to a handful of hours for older days.
    # Decontamination (#540): days where HEM itself commanded a non-zero LWT
    # offset must not train k. X_day is computed from the NATURAL curve while
    # y_day (measured heating) includes the offset-induced draw, so offset
    # days bias k upward — observed June 2026: k drifted 0.033 → 0.067
    # learning from the very heating the offsets caused.
    contaminated_days: set[str] = set()
    try:
        for s_iso, e_iso in get_nonzero_lwt_offset_windows(
            start_day.isoformat(), end_day.isoformat()
        ):
            contaminated_days.add(s_iso[:10])
            contaminated_days.add(e_iso[:10])  # midnight-crossing windows
    except Exception:  # pragma: no cover — decontamination is best-effort
        logger.exception("lwt k-calibration: offset-window lookup failed")

    pairs: list[tuple[float, float, str]] = []  # (X_day, y_day, date)
    skipped_no_meteo: list[str] = []
    skipped_outlier: list[str] = []
    skipped_hem_offset: list[str] = []
    with _lock:
        conn = get_connection()
        try:
            for row in obs_rows:
                d = str(row["date"])
                if d in contaminated_days:
                    skipped_hem_offset.append(d)
                    continue
                kwh_heating = float(row["kwh_heating"])
                cur = conn.execute(
                    """SELECT slot_time, temp_c FROM (
                           SELECT slot_time, temp_c, forecast_fetch_at_utc
                             FROM meteo_forecast_history
                            WHERE substr(slot_time, 1, 10) = ?
                              AND temp_c IS NOT NULL
                           UNION ALL
                           SELECT slot_time, temp_c, forecast_fetch_at_utc
                             FROM meteo_forecast_value
                            WHERE substr(slot_time, 1, 10) = ?
                              AND temp_c IS NOT NULL
                       ) AS u
                       WHERE forecast_fetch_at_utc = (
                           SELECT MAX(f) FROM (
                               SELECT forecast_fetch_at_utc AS f
                                 FROM meteo_forecast_history
                                WHERE slot_time = u.slot_time AND temp_c IS NOT NULL
                               UNION ALL
                               SELECT forecast_fetch_at_utc AS f
                                 FROM meteo_forecast_value
                                WHERE slot_time = u.slot_time AND temp_c IS NOT NULL
                           )
                       )
                       GROUP BY slot_time""",
                    (d, d),
                )
                slot_temps = cur.fetchall()
                # Need ≥ 12 hours = ≥ 24 half-hour slots for the day to count.
                # Half-hourly cadence is the canonical resolution; older fetches
                # are sometimes hourly only (= 12 rows = 12 hours), so accept
                # ≥ 12 rows as a fallback.
                if len(slot_temps) < 12:
                    skipped_no_meteo.append(d)
                    continue
                # X_day in °C·h. Δt per row depends on the snapshot cadence:
                #   24 rows  ⇒ hourly,    Δt = 1 h
                #   48 rows  ⇒ half-hour, Δt = 0.5 h
                # Use the inverse of the row count over 24 hours so we honour
                # whichever cadence the snapshot used.
                slot_h = 24.0 / max(1, len(slot_temps))
                x_day = sum(
                    max(0.0, get_lwt_base_c(float(rr["temp_c"])) - 18.0)
                    for rr in slot_temps
                ) * slot_h
                if x_day <= 0.0 and kwh_heating > 0.5:
                    # Warm day predicted but real heating consumption — likely
                    # DHW mis-attribution or anomalous setpoint. Drop.
                    skipped_outlier.append(d)
                    continue
                pairs.append((x_day, kwh_heating, d))
        finally:
            conn.close()

    if len(pairs) < min_samples:
        return {
            "status": "skipped",
            "reason": f"only {len(pairs)} usable day(s); need ≥ {min_samples}",
            "window_days": window_days,
            "samples": len(pairs),
            "skipped_no_meteo": len(skipped_no_meteo),
            "skipped_outlier": len(skipped_outlier),
        }

    # Outlier filter: drop days where observed/predicted ratio (using the
    # default k as anchor) is > 3× or < 1/3×. The remaining set fits k
    # robustly without leverage from anomalous days (open windows, party
    # events, sensor glitches).
    from .physics import _KW_PER_DEGC_LWT_DEFAULT
    anchored = [
        (x, y, d) for x, y, d in pairs
        if x > 0 and 1.0 / 3.0 <= (y / max(1e-9, x * _KW_PER_DEGC_LWT_DEFAULT)) <= 3.0
    ]
    if len(anchored) < min_samples:
        return {
            "status": "skipped",
            "reason": f"after outlier filter only {len(anchored)} day(s); need ≥ {min_samples}",
            "window_days": window_days,
            "samples": len(anchored),
            "raw_pairs": len(pairs),
        }

    # Least-squares through origin: k = Σ(x·y) / Σ(x²)
    sxy = sum(x * y for x, y, _ in anchored)
    sxx = sum(x * x for x, _, _ in anchored)
    if sxx <= 0:
        return {"status": "skipped", "reason": "zero variance in X"}
    k = sxy / sxx

    # Residual stats for audit
    residuals = [y - k * x for x, y, _ in anchored]
    rmse = (sum(r * r for r in residuals) / len(residuals)) ** 0.5
    bias = sum(residuals) / len(residuals)

    return {
        "status": "ok",
        "k_per_degc": float(k),
        "samples": len(anchored),
        "window_days": window_days,
        "rmse_kwh": float(rmse),
        "bias_kwh": float(bias),
        "raw_pairs": len(pairs),
        "skipped_no_meteo": len(skipped_no_meteo),
        "skipped_outlier_pre": len(skipped_outlier),
        "skipped_hem_offset": len(skipped_hem_offset),
        "outliers_filtered": len(pairs) - len(anchored),
    }


def get_building_thermal_calibration() -> dict[str, Any] | None:
    """Latest W2 building thermal calibration row, or ``None`` when empty.
    Single-row PK seek — cheap enough for the estimator's per-call readers."""
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                "SELECT * FROM building_thermal_calibration WHERE id = 1"
            )
            row = cur.fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


_THERMAL_CAL_COLS = (
    "tau_hours", "tau_r2_median", "tau_episodes", "tau_window_days",
    "tau_computed_at", "ua_w_per_k", "ua_r2", "ua_samples", "ua_window_days",
    "ua_assumed_cop", "ua_source", "ua_computed_at", "c_kwh_per_k", "c_source",
    "c_ua_basis_w_per_k",
)


def set_thermal_learning_progress(result: dict[str, Any]) -> None:
    """Persist the learner's last-run summary (W2 observability, #540)."""
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT OR REPLACE INTO thermal_learning_progress
                   (id, updated_at, result_json) VALUES (1, ?, ?)""",
                (datetime.now(UTC).isoformat(), json.dumps(result, default=str)),
            )
            conn.commit()
        finally:
            conn.close()


def get_thermal_learning_progress() -> dict[str, Any] | None:
    """The learner's last-run summary + when it ran (None before the first run)."""
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute(
                "SELECT updated_at, result_json FROM thermal_learning_progress WHERE id = 1"
            ).fetchone()
            if not r:
                return None
            try:
                res = json.loads(r["result_json"])
            except (TypeError, ValueError):
                res = None
            return {"updated_at": r["updated_at"], "result": res}
        finally:
            conn.close()


def upsert_building_thermal_calibration(fields: dict[str, Any]) -> None:
    """Replace the single ``building_thermal_calibration`` row. ``fields`` may
    carry any subset of the columns (the W2 refresh merges skipped components
    from the prior row before calling); unknown keys are ignored."""
    from datetime import UTC as _UTC, datetime as _dt
    vals = [fields.get(c) for c in _THERMAL_CAL_COLS]
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                f"""INSERT OR REPLACE INTO building_thermal_calibration
                    (id, {', '.join(_THERMAL_CAL_COLS)}, computed_at)
                    VALUES (1, {', '.join('?' * len(_THERMAL_CAL_COLS))}, ?)""",
                (*vals, _dt.now(_UTC).isoformat()),
            )
            conn.commit()
        finally:
            conn.close()


def get_meteo_temps_range(start_day_iso: str, end_day_iso: str) -> list[tuple[str, float]]:
    """Freshest outdoor ``(slot_time, temp_c)`` per slot over an inclusive
    UTC-day range, from the ``meteo_forecast_value ∪ meteo_forecast_history``
    union (same freshest-per-slot rule as
    :func:`compute_daikin_lwt_kw_calibration`, for the W2 thermal learner's
    outdoor series). ONE range scan + a Python last-wins pass — the per-day
    correlated-subquery variant cost ~0.4 s/day under the global lock, which
    would have made a 30-day nightly refresh a multi-second lock hold."""
    start = start_day_iso
    end_excl = (date.fromisoformat(end_day_iso) + timedelta(days=1)).isoformat()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """SELECT slot_time, temp_c, forecast_fetch_at_utc
                     FROM meteo_forecast_history
                    WHERE slot_time >= ? AND slot_time < ? AND temp_c IS NOT NULL
                   UNION ALL
                   SELECT slot_time, temp_c, forecast_fetch_at_utc
                     FROM meteo_forecast_value
                    WHERE slot_time >= ? AND slot_time < ? AND temp_c IS NOT NULL
                   ORDER BY slot_time, forecast_fetch_at_utc""",
                (start, end_excl, start, end_excl),
            )
            freshest: dict[str, float] = {}
            for r in cur.fetchall():
                freshest[str(r["slot_time"])] = float(r["temp_c"])  # last = freshest
            return sorted(freshest.items())
        finally:
            conn.close()


LWT_K_CLAMP_MIN: float = 0.03
LWT_K_CLAMP_MAX: float = 0.10
LWT_K_OUTCOME_KV = "lwt_k_calibration_last"
LWT_K_ANCHOR_KV = "lwt_k_day_anchor"
LWT_K_MAX_REL_CI = 0.5  # reject when (ci_hi - ci_lo) / k exceeds this


def fit_lwt_kw_daily(
    *,
    as_of: date | None = None,
    window_days: int = 30,
    min_days: int = 14,
    min_coverage: float = 0.9,
    boot_reps: int = 400,
) -> dict[str, Any]:
    """#928 — offset-aware fit of k (kW per degC of LWT above 18) on DAILY Onecta totals.

    Per LOCAL day d (the unit is never selected: ``daikin_consumption_2hourly`` keeps
    ``onecta_cache`` only where the meter disagreed with the k-based telemetry model, a
    survivorship bias; the daily table has no such selection)::

        kwh_heating(d) = k * sum_X(d) + b * sum_off(d)
        sum_X   = sum over the day's 30-min slots of max(0, curve_LWT(T_out) - 18) * 0.5 h
        sum_off = sum over the slots of the commanded/device offset * 0.5 h

    ``kwh_heating`` is already the Onecta space-heating split (DHW excluded). Only
    ``source='onecta_cache'`` days with >= ``min_coverage`` of the day's slots in
    ``lwt_learning_log`` count; away / vacation / holiday / return / non-normal-preset
    days (:func:`_hard_away_dates`) are dropped. HEM offset days are INCLUDED: ``b`` absorbs
    the echo. CI = bootstrap over days. Returns ``status`` ``ok`` | ``skipped``.
    """
    import random

    from .physics import get_lwt_base_c

    try:
        tz = ZoneInfo(str(getattr(config, "BULLETPROOF_TIMEZONE", "Europe/London")))
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("UTC")
    today = as_of or datetime.now(tz).date()
    start = today - timedelta(days=window_days)
    start_s, end_s = start.isoformat(), today.isoformat()  # the as-of day itself is incomplete
    try:
        away, return_days, non_rep = _hard_away_dates(f"{start_s}T00:00:00Z", tz)
    except Exception:  # noqa: BLE001
        logger.warning("lwt k fit [away-days]: lookup failed", exc_info=True)
        away, return_days, non_rep = set(), set(), set()
    excluded_days = away | return_days | non_rep

    lo_utc = datetime.combine(start - timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    hi_utc = datetime.combine(today + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    with _lock:
        conn = get_connection()
        try:
            daily = conn.execute(
                """SELECT date, kwh_heating, fetched_at FROM daikin_consumption_daily
                   WHERE source = 'onecta_cache' AND date >= ? AND date < ?
                     AND kwh_heating IS NOT NULL""",
                (start_s, end_s),
            ).fetchall()
            log_rows = conn.execute(
                """SELECT slot_time_utc, device_offset, offset_written, outdoor_real_c
                   FROM lwt_learning_log
                   WHERE slot_time_utc >= ? AND slot_time_utc < ? AND outdoor_real_c IS NOT NULL""",
                (lo_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), hi_utc.strftime("%Y-%m-%dT%H:%M:%SZ")),
            ).fetchall()
        finally:
            conn.close()

    per_day: dict[str, list[float]] = {}  # local date -> [sumX, sumOff, n_slots]
    for r in log_rows:
        off = r["device_offset"] if r["device_offset"] is not None else r["offset_written"]
        if off is None:
            continue
        try:
            t = datetime.fromisoformat(str(r["slot_time_utc"]).replace("Z", "+00:00")).astimezone(tz)
        except ValueError:
            continue
        acc = per_day.setdefault(t.date().isoformat(), [0.0, 0.0, 0.0])
        acc[0] += max(0.0, float(get_lwt_base_c(float(r["outdoor_real_c"]))) - 18.0) * 0.5
        acc[1] += float(off) * 0.5
        acc[2] += 1.0

    rows: list[tuple[str, float, float, float]] = []  # date, y_kwh, sumX, sumOff
    n_away = n_cov = n_nolog = n_partial = 0
    for r in daily:
        d = str(r["date"])
        if d in excluded_days:
            n_away += 1
            continue
        # The weekly 02:35 batch also writes the PARTIAL current day: only rows fetched at/after
        # local midnight at the END of the date are complete.
        try:
            end_of_day = datetime.combine(date.fromisoformat(d) + timedelta(days=1), datetime.min.time(), tzinfo=tz)
            fa = datetime.fromisoformat(str(r["fetched_at"]).replace("Z", "+00:00"))
            if fa.tzinfo is None:
                fa = fa.replace(tzinfo=UTC)
            if fa < end_of_day:
                n_partial += 1
                continue
        except (ValueError, TypeError):
            n_partial += 1
            continue
        acc = per_day.get(d)
        if acc is None:
            n_nolog += 1
            continue
        dd = date.fromisoformat(d)
        n_exp = round((datetime.combine(dd + timedelta(days=1), datetime.min.time(), tzinfo=tz).astimezone(UTC)
                       - datetime.combine(dd, datetime.min.time(), tzinfo=tz).astimezone(UTC)).total_seconds() / 1800.0)
        if acc[2] < min_coverage * n_exp:
            n_cov += 1
            continue
        scale = n_exp / acc[2]  # fill the few missing slots at the day's mean
        rows.append((d, float(r["kwh_heating"]), acc[0] * scale, acc[1] * scale))

    base = {
        "as_of": today.isoformat(), "window_days": window_days, "n_days": len(rows),
        "excluded_away_days": n_away, "excluded_low_coverage_days": n_cov, "excluded_no_log_days": n_nolog,
        "excluded_partial_days": n_partial,
    }
    if len(rows) < min_days:
        return {**base, "status": "skipped",
                "reason": f"evidence too thin: {len(rows)} usable day(s); need >= {min_days}"}

    ys = [r[1] for r in rows]
    xs = [r[2] for r in rows]
    os_ = [r[3] for r in rows]
    n = len(rows)
    mo = sum(os_) / n
    use_off = (sum((o - mo) ** 2 for o in os_) / n) ** 0.5 > 0.5  # K*h/day; flat offsets cannot identify b

    def _fit(idx: list[int]) -> tuple[float, float]:
        """No-intercept least squares via the 2x2 normal equations (pure Python, no numpy)."""
        sxx = sum(xs[i] * xs[i] for i in idx)
        sxy = sum(xs[i] * ys[i] for i in idx)
        if not use_off:
            return (sxy / sxx if sxx > 0 else 0.0), 0.0
        soo = sum(os_[i] * os_[i] for i in idx)
        sxo = sum(xs[i] * os_[i] for i in idx)
        soy = sum(os_[i] * ys[i] for i in idx)
        det = sxx * soo - sxo * sxo
        if abs(det) <= 1e-12 * max(1.0, sxx * soo):
            return (sxy / sxx if sxx > 0 else 0.0), 0.0
        return (sxy * soo - soy * sxo) / det, (soy * sxx - sxy * sxo) / det

    k, b = _fit(list(range(n)))
    resid = [ys[i] - k * xs[i] - b * os_[i] for i in range(n)]
    my = sum(ys) / n
    sst = sum((y_ - my) ** 2 for y_ in ys)
    r2 = 1.0 - sum(e * e for e in resid) / sst if sst > 0 else 0.0
    rng = random.Random(0)
    ks = sorted(_fit([rng.randrange(n) for _ in range(n)])[0] for _ in range(boot_reps))

    def _pct(q: float) -> float:  # linear interpolation, like numpy.percentile
        pos = (len(ks) - 1) * q / 100.0
        lo_i = int(pos)
        hi_i = min(lo_i + 1, len(ks) - 1)
        return ks[lo_i] + (ks[hi_i] - ks[lo_i]) * (pos - lo_i)

    ci_lo, ci_hi = _pct(2.5), _pct(97.5)
    return {
        **base, "status": "ok", "k_per_degc": k, "b_kw_per_k": b, "offset_term": use_off,
        "ci_lo": ci_lo, "ci_hi": ci_hi, "rel_ci": (ci_hi - ci_lo) / k if k > 0 else float("inf"),
        "r2": r2, "rmse_kwh": (sum(e * e for e in resid) / n) ** 0.5, "bias_kwh": sum(resid) / n,
        "y_sum_kwh": float(sum(ys)),
        "_X": xs, "_O": os_, "_y": ys,
    }


def lwt_k_pred_vs_meas(fit: dict[str, Any], k: float) -> float:
    """Predicted / measured daily heating kWh for ``k`` (offset term at the fitted b)."""
    pred = sum(k * x + float(fit.get("b_kw_per_k") or 0.0) * o for x, o in zip(fit["_X"], fit["_O"]))
    return pred / max(1e-9, sum(fit["_y"]))


def _fmt(v: Any, nd: int = 4) -> str:
    return "-" if v is None else f"{float(v):.{nd}f}"


def _record_lwt_k_outcome(outcome: dict[str, Any]) -> bool:
    """Always store the outcome in ``kv_state``; INFO-log only on a change / state transition
    (the refresh runs on every solve, ~20-45x a day)."""
    outcome["at"] = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    sig = "|".join(str(x) for x in (
        outcome.get("outcome"), outcome.get("reason_code"),
        None if outcome.get("k_candidate") is None else round(float(outcome["k_candidate"]), 3),
        None if outcome.get("k_applied") is None else round(float(outcome["k_applied"]), 3),
    ))
    outcome["sig"] = sig
    prev_sig = None
    try:
        prev_sig = json.loads(get_kv(LWT_K_OUTCOME_KV) or "{}").get("sig")
    except Exception:  # noqa: BLE001
        logger.warning("lwt k calibration [record]: previous outcome unreadable", exc_info=True)
    changed = sig != prev_sig
    if changed and outcome.get("outcome") == "blocked":
        logger.warning("daikin_lwt_calibration: BLOCKED (%s): %s", outcome.get("reason_code"), outcome.get("reason"))
    elif changed:
        logger.info(
            "daikin_lwt_calibration: %s%s k_prev=%s k_raw=%s k_candidate=%s k_applied=%s ci=[%s,%s] "
            "b=%s days=%s r2=%s step_limited=%s clamped=%s",
            outcome.get("outcome"),
            f" ({outcome['reason']})" if outcome.get("reason") else "",
            _fmt(outcome.get("k_prev")), _fmt(outcome.get("k_raw")), _fmt(outcome.get("k_candidate")),
            _fmt(outcome.get("k_applied")), _fmt(outcome.get("ci_lo")), _fmt(outcome.get("ci_hi")),
            _fmt(outcome.get("b_kw_per_k")), outcome.get("n_days"), _fmt(outcome.get("r2"), 2),
            outcome.get("step_limited"), outcome.get("clamped"),
        )
    try:
        set_kv(LWT_K_OUTCOME_KV, json.dumps(outcome, default=str))
    except Exception:  # noqa: BLE001 — observability must not break the solve
        logger.warning("lwt k calibration [record]: kv write failed", exc_info=True)
    return changed


def _lwt_k_day_anchor(prev_k: float | None, local_today: date) -> float:
    """k at the start of the local day: the step bound is measured against it, so the
    per-solve refresh cannot compound ±step% many times a day. No row -> physics default."""
    from .physics import _KW_PER_DEGC_LWT_DEFAULT

    try:
        a = json.loads(get_kv(LWT_K_ANCHOR_KV) or "{}")
        if a.get("date") == local_today.isoformat() and a.get("k"):
            return float(a["k"])
    except Exception:  # noqa: BLE001
        logger.warning("lwt k calibration [anchor]: read failed", exc_info=True)
    k0 = prev_k if prev_k else _KW_PER_DEGC_LWT_DEFAULT
    try:
        set_kv(LWT_K_ANCHOR_KV, json.dumps({"date": local_today.isoformat(), "k": k0}))
    except Exception:  # noqa: BLE001
        logger.warning("lwt k calibration [anchor]: write failed", exc_info=True)
    return k0


def refresh_daikin_lwt_kw_calibration(*, as_of: date | None = None) -> dict[str, Any]:
    """Recompute k, bound the step per local day, and (only when live) upsert (#928).

    Modes: ``LWT_K_CALIBRATION_ENABLED`` false + ``LWT_K_CALIBRATION_SHADOW`` true (default)
    = shadow: the candidate is computed, logged and stored in
    ``kv_state[lwt_k_calibration_last]`` but never written. Writes happen only when
    ENABLED and not SHADOW. ENABLED false and SHADOW false = frozen (nothing computed).
    Outcomes: ``applied`` | ``shadow`` | ``rejected`` | ``skipped`` | ``frozen`` | ``error``.
    Previous k is kept on everything but ``applied``. The kv record is written on EVERY call.
    """
    out: dict[str, Any] = {}
    enabled = bool(getattr(config, "LWT_K_CALIBRATION_ENABLED", False))
    shadow = bool(getattr(config, "LWT_K_CALIBRATION_SHADOW", True))
    out["mode"] = "live" if (enabled and not shadow) else ("shadow" if (enabled or shadow) else "frozen")
    stage = "read-prev"
    try:
        prev = get_daikin_lwt_kw_calibration()
        prev_k = float(prev["k_per_degc"]) if prev else None
        out["k_prev"] = prev_k
        if out["mode"] == "frozen":
            out.update(outcome="frozen", reason="calibration disabled and shadow off", reason_code="frozen",
                       k_applied=prev_k)
            _record_lwt_k_outcome(out)
            return out
        if (out["mode"] == "live" and bool(getattr(config, "LP_W3_SPACE_FLOOR_ENABLED", False))
                and float(getattr(config, "LP_W3_SPACE_FLOOR_KW_PER_K", 0.0) or 0.0) <= 0.0):
            # Enable order: with the #921 floor on and s unset the floor follows k, and a lower k
            # under-plans space heat (replay: -22 %). Set LP_W3_SPACE_FLOOR_KW_PER_K first.
            out.update(outcome="blocked", reason_code="floor_slope_unset", k_applied=prev_k,
                       reason="LP_W3_SPACE_FLOOR_ENABLED is on and LP_W3_SPACE_FLOOR_KW_PER_K=0: "
                              "set the floor slope before letting k write")
            _record_lwt_k_outcome(out)
            return out
        min_days = int(getattr(config, "LWT_K_MIN_DAYS", 14))
        max_step = max(0.0, float(getattr(config, "LWT_K_MAX_STEP_PCT", 15.0))) / 100.0
        stage = "fit"
        fit = fit_lwt_kw_daily(as_of=as_of, min_days=min_days)
        for key in ("n_days", "r2", "ci_lo", "ci_hi", "rel_ci", "b_kw_per_k", "as_of", "y_sum_kwh"):
            if key in fit:
                out[key] = fit[key]
        if fit.get("status") != "ok":
            out.update(outcome="skipped", reason=fit.get("reason"), reason_code="thin", k_applied=prev_k)
            _record_lwt_k_outcome(out)
            return out
        k_raw = float(fit["k_per_degc"])
        out["k_raw"] = k_raw
        reason = code = None
        if not math.isfinite(k_raw) or k_raw <= 0:
            reason, code = f"non-positive k ({k_raw:.4f})", "nonpositive"
        elif not math.isfinite(fit["rel_ci"]) or fit["rel_ci"] > LWT_K_MAX_REL_CI:
            reason, code = f"CI too wide ((hi-lo)/k={fit['rel_ci']:.2f} > {LWT_K_MAX_REL_CI})", "wide_ci"
        elif fit["r2"] < 0.2:
            reason, code = f"weak fit (r2={fit['r2']:.2f} < 0.20)", "weak_r2"
        if reason:
            out.update(outcome="rejected", reason=reason, reason_code=code, k_applied=prev_k)
            _record_lwt_k_outcome(out)
            return out
        stage = "bound"
        tz = ZoneInfo(str(getattr(config, "BULLETPROOF_TIMEZONE", "Europe/London")))
        local_today = as_of or datetime.now(tz).date()
        anchor = _lwt_k_day_anchor(prev_k, local_today)
        lo, hi = anchor * (1.0 - max_step), anchor * (1.0 + max_step)
        k_new = min(max(k_raw, lo), hi)
        k_bounded = min(max(k_new, LWT_K_CLAMP_MIN), LWT_K_CLAMP_MAX)
        out.update(k_candidate=k_bounded, step_limited=k_new != k_raw, clamped=k_bounded != k_new,
                   day_anchor=anchor)
        if out["mode"] != "live":
            out.update(outcome="shadow", reason="shadow mode: candidate not written", reason_code="shadow",
                       k_applied=prev_k)
            _record_lwt_k_outcome(out)
            return out
        stage = "write"
        upsert_daikin_lwt_kw_calibration(
            k_per_degc=k_bounded, samples=int(fit["n_days"]), window_days=int(fit["window_days"]),
            rmse_kwh=float(fit["rmse_kwh"]), bias_kwh=float(fit["bias_kwh"]),
        )
        out.update(outcome="applied", k_applied=k_bounded)
        stage = "record"
        _record_lwt_k_outcome(out)
        return out
    except Exception as exc:  # noqa: BLE001 — never block the solve, but never be silent
        logger.warning("daikin_lwt_calibration [%s] failed: %r", stage, exc, exc_info=True)
        out.update(outcome="error", reason=f"{stage}: {exc!r}", reason_code=f"error_{stage}")
        try:
            _record_lwt_k_outcome(out)
        except Exception:  # noqa: BLE001
            logger.warning("daikin_lwt_calibration [record-after-error] failed", exc_info=True)
        return out


# ---------------------------------------------------------------------------
# #833 — comfort feedback + kv_state
# ---------------------------------------------------------------------------

COMFORT_VERDICTS = ("cold", "ok", "hot")
COMFORT_SOURCES = ("telegram", "api", "ui", "openclaw")


def get_kv(key: str, default: str | None = None) -> str | None:
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute("SELECT value FROM kv_state WHERE key = ?", (key,)).fetchone()
            return str(r[0]) if r else default
        except sqlite3.OperationalError:
            return default
        finally:
            conn.close()


def set_kv(key: str, value: str) -> None:
    ts = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """INSERT INTO kv_state (key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
                (key, str(value), ts),
            )
            conn.commit()
        finally:
            conn.close()


def normalize_comfort_band(k: str | None) -> str | None:
    """Agile tier keys that mean 'peak' collapse to ``peak`` (#833)."""
    k = (k or "").strip().lower()
    if not k:
        return None
    return "peak" if k in ("severe_peak", "expensive") else k


def _comfort_context(now: datetime) -> dict[str, Any]:
    """Best-effort snapshot of the house at feedback time. Every field is
    independently guarded: a missing source leaves its field None."""
    from .config import config

    ctx: dict[str, Any] = {"indoor_c": None, "rooms_json": None, "outdoor_c": None,
                           "lwt_offset_c": None, "band": None,
                           "lwt_source": str(getattr(config, "DAIKIN_LWT_SOURCE", "") or "") or None}
    try:
        ind = get_latest_indoor_reading(max_age_minutes=int(getattr(config, "INDOOR_SENSOR_STALE_MINUTES", 30) or 30))
        if ind:
            ctx["indoor_c"] = ind.get("temp_c")
            ctx["rooms_json"] = json.dumps(ind.get("rooms_c") or {})
    except Exception:  # noqa: BLE001
        pass
    try:
        t = get_latest_daikin_telemetry(source="live")
        if t and t.get("outdoor_temp_c") is not None:
            ctx["outdoor_c"] = float(t["outdoor_temp_c"])
    except Exception:  # noqa: BLE001
        pass
    try:
        from zoneinfo import ZoneInfo

        from .analytics.load_expected import band_windows_for_day

        tz = ZoneInfo(str(getattr(config, "BULLETPROOF_TIMEZONE", "Europe/London") or "Europe/London"))
        day = now.astimezone(tz).date()
        wins, _kind = band_windows_for_day(day, tz)
        for w in wins:
            if w.start_utc <= now < w.end_utc:
                k = str(w.key or w.label or "")
                k = k[5:] if k.startswith("band_") else k
                ctx["band"] = normalize_comfort_band(k)
                break
    except Exception:  # noqa: BLE001
        pass
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo(str(getattr(config, "BULLETPROOF_TIMEZONE", "Europe/London") or "Europe/London"))
        local = now.astimezone(tz).date()
        for d in (local, local + timedelta(days=1), local - timedelta(days=1)):
            for r in get_actions_for_plan_date(d.isoformat(), device="daikin"):
                if r.get("action_type") != "lwt_preheat" or r.get("status") != "active":
                    continue
                st = datetime.fromisoformat(str(r["start_time"]).replace("Z", "+00:00"))
                en = datetime.fromisoformat(str(r["end_time"]).replace("Z", "+00:00"))
                if st <= now < en and isinstance(r.get("params"), dict) and "lwt_offset" in r["params"]:
                    ctx["lwt_offset_c"] = float(r["params"]["lwt_offset"])
                    raise StopIteration
    except StopIteration:
        pass
    except Exception:  # noqa: BLE001
        pass
    return ctx


def insert_comfort_feedback(
    *, verdict: str, source: str = "api", room: str | None = None,
    note: str | None = None, now: datetime | None = None,
) -> dict[str, Any]:
    """Store one comfort verdict, enriched with the house context at ``now``."""
    verdict = str(verdict).strip().lower()
    if verdict not in COMFORT_VERDICTS:
        raise ValueError(f"verdict must be one of {COMFORT_VERDICTS}")
    if source not in COMFORT_SOURCES:
        raise ValueError(f"source must be one of {COMFORT_SOURCES}")
    now = (now or datetime.now(UTC)).astimezone(UTC)
    room = (str(room).strip().lower() or None) if room else None
    note = (str(note).strip()[:500] or None) if note else None
    ctx = _comfort_context(now)
    at = now.isoformat().replace("+00:00", "Z")
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT INTO comfort_feedback
                   (at_utc, source, verdict, room, note, indoor_c, rooms_json, outdoor_c,
                    lwt_offset_c, band, lwt_source, created_at_utc)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (at, source, verdict, room, note, ctx["indoor_c"], ctx["rooms_json"],
                 ctx["outdoor_c"], ctx["lwt_offset_c"], ctx["band"], ctx["lwt_source"],
                 datetime.now(UTC).isoformat().replace("+00:00", "Z")),
            )
            conn.commit()
            rid = cur.lastrowid
            r = conn.execute("SELECT * FROM comfort_feedback WHERE id = ?", (rid,)).fetchone()
        finally:
            conn.close()
    return _comfort_row(r)


def _comfort_row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    try:
        d["rooms_c"] = json.loads(d.get("rooms_json") or "{}")
    except (json.JSONDecodeError, TypeError):
        d["rooms_c"] = {}
    return d


def get_comfort_feedback(days: int = 30, *, since_utc: str | None = None,
                         until_utc: str | None = None) -> list[dict[str, Any]]:
    """Feedback rows, oldest first, for the last ``days`` (or an explicit window)."""
    start = since_utc or (datetime.now(UTC) - timedelta(days=int(days))).isoformat().replace("+00:00", "Z")
    q = "SELECT * FROM comfort_feedback WHERE at_utc >= ?"
    args: list[Any] = [start]
    if until_utc:
        q += " AND at_utc < ?"
        args.append(until_utc)
    q += " ORDER BY at_utc, id"
    with _lock:
        conn = get_connection()
        try:
            return [_comfort_row(r) for r in conn.execute(q, args).fetchall()]
        finally:
            conn.close()

# --- #832 tuning suggestions -------------------------------------------------

def save_tuning_suggestions(rows: list[dict]) -> int:
    """Persist suggestion rows (each: week_start, key, current_value, suggested_value,
    delta_pence_per_week, delta_comfort_hours, verdict, payload dict). Returns count."""
    import json as _json
    from datetime import UTC, datetime
    built = datetime.now(UTC).isoformat()
    with _lock:
        conn = get_connection()
        try:
            for r in rows:
                conn.execute(
                    """INSERT INTO tuning_suggestions
                       (built_at_utc, week_start, key, current_value, suggested_value,
                        delta_pence_per_week, delta_comfort_hours, verdict, payload_json)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (built, r["week_start"], r["key"], str(r.get("current_value")),
                     str(r.get("suggested_value")), r.get("delta_pence_per_week"),
                     r.get("delta_comfort_hours"), r["verdict"],
                     _json.dumps(r.get("payload") or {}, default=str)),
                )
            conn.commit()
        finally:
            conn.close()
    return len(rows)


def list_tuning_suggestions(weeks: int = 4) -> list[dict]:
    """Rows for the last ``weeks`` distinct week_start values, newest first."""
    import json as _json
    with _lock:
        conn = get_connection()
        try:
            weeks_rows = conn.execute(
                "SELECT DISTINCT week_start FROM tuning_suggestions ORDER BY week_start DESC LIMIT ?",
                (max(1, int(weeks)),),
            ).fetchall()
            if not weeks_rows:
                return []
            ws = [r[0] for r in weeks_rows]
            q = ",".join("?" * len(ws))
            rows = conn.execute(
                f"SELECT * FROM tuning_suggestions WHERE week_start IN ({q}) "
                "ORDER BY week_start DESC, built_at_utc DESC, id ASC", ws,
            ).fetchall()
        finally:
            conn.close()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = _json.loads(d.pop("payload_json") or "{}")
        except Exception:
            d["payload"] = {}
        out.append(d)
    return out


# --- #876 auto-tune change ledger ---------------------------------------------

_AUTO_TUNE_FIELDS = ("old_value", "new_value", "source", "applied_at", "baseline_json",
                     "status", "evaluated_at", "evidence_json", "frozen_until", "note", "intent")


def _auto_tune_row(r: Any) -> dict[str, Any]:
    d = dict(r)
    for src, dst in (("baseline_json", "baseline"), ("evidence_json", "evidence")):
        try:
            d[dst] = json.loads(d.get(src) or "null") or {}
        except (TypeError, ValueError):
            d[dst] = {}
    return d


def _utc_z(ts: datetime | None = None) -> str:
    return (ts or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def insert_auto_tune_change(
    *,
    key: str,
    new_value: Any,
    source: str,
    status: str,
    old_value: Any = None,
    applied_at: str | None = None,
    baseline: dict[str, Any] | None = None,
    evidence: dict[str, Any] | None = None,
    frozen_until: str | None = None,
    note: str | None = None,
    evaluated_at: str | None = None,
    intent: str | None = None,
) -> int:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """INSERT INTO auto_tune_changes
                   (key, old_value, new_value, source, applied_at, baseline_json, status,
                    evaluated_at, evidence_json, frozen_until, note, intent)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, None if old_value is None else str(old_value), str(new_value), source,
                 applied_at or _utc_z(), json.dumps(baseline or {}, default=str), status,
                 evaluated_at, json.dumps(evidence, default=str) if evidence is not None else None,
                 frozen_until, note, intent),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()


def get_auto_tune_changes(limit: int = 20, key: str | None = None,
                          status: str | None = None, *, exclude_status: str | None = None,
                          oldest_first: bool = False) -> list[dict[str, Any]]:
    """Newest-first ledger rows (``baseline`` / ``evidence`` parsed);
    ``oldest_first`` orders by id ascending instead."""
    q, args = "SELECT * FROM auto_tune_changes WHERE 1=1", []
    if key:
        q += " AND key = ?"
        args.append(key)
    if status:
        q += " AND status = ?"
        args.append(status)
    if exclude_status:
        q += " AND status != ?"
        args.append(exclude_status)
    q += " ORDER BY id ASC LIMIT ?" if oldest_first else " ORDER BY applied_at DESC, id DESC LIMIT ?"
    args.append(max(1, int(limit)))
    with _lock:
        conn = get_connection()
        try:
            return [_auto_tune_row(r) for r in conn.execute(q, args).fetchall()]
        finally:
            conn.close()


def get_auto_tune_change(change_id: int) -> dict[str, Any] | None:
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute("SELECT * FROM auto_tune_changes WHERE id = ?", (int(change_id),)).fetchone()
            return _auto_tune_row(r) if r else None
        finally:
            conn.close()


def get_active_auto_tune_change() -> dict[str, Any] | None:
    """The single ``evaluating`` row, or None."""
    rows = get_auto_tune_changes(1, status="evaluating")
    return rows[0] if rows else None


def update_auto_tune_change(change_id: int, **fields: Any) -> bool:
    """Update columns of one ledger row. ``baseline`` / ``evidence`` dicts are
    serialised into their ``*_json`` columns."""
    sets, args = [], []
    for k, v in fields.items():
        if k in ("baseline", "evidence"):
            k, v = f"{k}_json", json.dumps(v, default=str)
        if k not in _AUTO_TUNE_FIELDS:
            raise ValueError(f"unknown auto_tune_changes column: {k}")
        sets.append(f"{k} = ?")
        args.append(v)
    if not sets:
        return False
    args.append(int(change_id))
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(f"UPDATE auto_tune_changes SET {', '.join(sets)} WHERE id = ?", args)
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def auto_tune_frozen_until(key: str, now: datetime | None = None) -> str | None:
    """Latest ``frozen_until`` among the key's rows, only if still in the future."""
    now_z = _utc_z(now)
    with _lock:
        conn = get_connection()
        try:
            r = conn.execute(
                "SELECT MAX(frozen_until) FROM auto_tune_changes WHERE key = ? AND frozen_until > ?",
                (key, now_z),
            ).fetchone()
            return r[0] if r and r[0] else None
        finally:
            conn.close()


def delete_auto_tune_change(change_id: int) -> bool:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("DELETE FROM auto_tune_changes WHERE id = ?", (int(change_id),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def auto_tune_key_summary(now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """One GROUP BY query: per key ``{active, frozen_until, last_status}``."""
    now_z = _utc_z(now)
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                """SELECT c.key,
                          MAX(CASE WHEN c.status = 'evaluating' THEN c.id END),
                          MAX(CASE WHEN c.frozen_until > ? THEN c.frozen_until END),
                          (SELECT c2.status FROM auto_tune_changes c2 WHERE c2.key = c.key
                           ORDER BY c2.id DESC LIMIT 1)
                   FROM auto_tune_changes c GROUP BY c.key""", (now_z,)).fetchall()
            return {r[0]: {"active": r[1], "frozen_until": r[2], "last_status": r[3]} for r in rows}
        finally:
            conn.close()
