"""#960 — optional morning warm-up row in the 04:00-07:00 cheap band.

Every clock is frozen (``_Clock``): the generator's past-date guard, the DB's
in-flight detection and the LP dispatch's live-cycle recovery all read it.
January dates, so London local == UTC.
"""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from src import db as _db
from src import dhw_bias, dhw_policy, state_machine
from src.config import config

TZ = ZoneInfo("Europe/London")
D = date(2027, 1, 12)  # a Tuesday
D1 = D + timedelta(days=1)
MORNING = "tank_morning_warmup"


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def _z(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


class _Clock(datetime):
    current = _at(D, 10)

    @classmethod
    def now(cls, tz=None):
        base = cls.current
        return base.astimezone(tz) if tz is not None else base.replace(tzinfo=None)


def _set(monkeypatch, **kw):
    for k, v in kw.items():
        monkeypatch.setitem(config._overrides, k, v)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    from src.scheduler import lp_dispatch

    db_path = str(tmp_path / "t.db")
    monkeypatch.setenv("DB_PATH", db_path)
    monkeypatch.setattr(config, "DB_PATH", db_path, raising=False)
    _Clock.current = _at(D, 10)
    for mod in (dhw_policy, _db, lp_dispatch):
        monkeypatch.setattr(mod, "datetime", _Clock)
    _db.init_db()
    _set(
        monkeypatch,
        DHW_WARMUP_START_HOUR_LOCAL=13,
        DHW_SETBACK_START_HOUR_LOCAL=16,
        DHW_TEMP_NORMAL_C=47,
        OPTIMIZATION_PRESET="normal",
        DHW_WARMUP_PRICE_AWARE_ENABLED="false",
        DHW_DYNAMIC_WINDOW_ENABLED="false",
        DAIKIN_CONTROL_MODE="active",
        DHW_MORNING_WARMUP_TARGET_C=47,
        DHW_MORNING_WARMUP_START_HOUR_LOCAL=4,
        DHW_MORNING_WARMUP_END_HOUR_LOCAL=7,
    )
    for k, v in {
        "BULLETPROOF_TIMEZONE": "Europe/London",
        "DHW_FIXED_SCHEDULE_ENABLED": True,
        "DHW_TEMP_SETBACK_C": 37.0,
        "DHW_FORECAST_AUTOSCALE_ENABLED": False,
        "DHW_BUCKET_BIAS_ENABLED": False,
        "DHW_LEGIONELLA_STANDOFF_ENABLED": False,
        "OPENCLAW_READ_ONLY": False,
        "OCTOPUS_TARIFF_CODE": "",
    }.items():
        monkeypatch.setattr(config, k, v, raising=False)
    yield


def _off(monkeypatch):
    _set(monkeypatch, DHW_MORNING_WARMUP_TARGET_C=0)


def _shape(rows):
    return [
        (r["action_type"], r["start_time"], r["end_time"], r["params"]["tank_temp"],
         r["params"]["tank_powerful"])
        for r in rows
    ]


_SINGLE = [
    ("tank_warmup", _z(_at(D, 13)), _z(_at(D, 16)), 47, False),
    ("tank_setback", _z(_at(D, 16)), _z(_at(D1, 13)), 37, False),
]
_SPLIT = [
    ("tank_warmup", _z(_at(D, 13)), _z(_at(D, 16)), 47, False),
    ("tank_setback", _z(_at(D, 16)), _z(_at(D1, 4)), 37, False),
    (MORNING, _z(_at(D1, 4)), _z(_at(D1, 7)), 47, False),
    ("tank_setback", _z(_at(D1, 7)), _z(_at(D1, 13)), 37, False),
]


# --- generator ---------------------------------------------------------------


def test_enabled_cycle_rows():
    assert _shape(dhw_policy.generate_daily_tank_schedule(D)) == _SPLIT


def test_off_rows_and_forecast_are_unchanged(monkeypatch):
    _off(monkeypatch)
    rows = dhw_policy.generate_daily_tank_schedule(D)
    assert _shape(rows) == _SINGLE
    assert all(
        set(r["params"]) == {"tank_power", "tank_temp", "tank_powerful", "dhw_policy"}
        for r in rows
    )
    slots = [_at(D1, 0) + timedelta(minutes=30 * i) for i in range(48)]
    e, temps = dhw_policy.forecast_dhw_load_per_slot(slots)
    expected = [0.03] * 48
    expected[26:32] = [0.45, 0.45, 0.06, 0.06, 0.06, 0.06]  # 13:00-16:00
    expected[40:44] = [0.12] * 4  # 20:00-22:00
    assert e == pytest.approx(expected)
    assert temps[8:14] == [37.0] * 6
    assert dhw_policy._nominal_daily_total_kwh("normal") == pytest.approx(sum(expected))


@pytest.mark.parametrize("start,end", [(7, 4), (5, 5), (4, 13), (14, 16)])
def test_misconfigured_window_keeps_single_setback(monkeypatch, start, end):
    _set(
        monkeypatch,
        DHW_MORNING_WARMUP_START_HOUR_LOCAL=start,
        DHW_MORNING_WARMUP_END_HOUR_LOCAL=end,
    )
    assert _shape(dhw_policy.generate_daily_tank_schedule(D)) == _SINGLE


@pytest.mark.parametrize("mode", ["guests", "vacation"])
def test_other_modes_have_no_morning_row(mode):
    rows = dhw_policy.generate_daily_tank_schedule(D, mode=mode)
    assert MORNING not in [r["action_type"] for r in rows]


@pytest.mark.parametrize("raw,applied", [(0, 0), (-3, 0), (12, 40), (44, 44), (60, 50)])
def test_target_clamp(monkeypatch, raw, applied):
    _set(monkeypatch, DHW_MORNING_WARMUP_TARGET_C=raw)
    assert config.DHW_MORNING_WARMUP_TARGET_C == applied


def test_settable_through_runtime_settings(monkeypatch):
    from src import runtime_settings as rts

    monkeypatch.delitem(config._overrides, "DHW_MORNING_WARMUP_TARGET_C")
    assert config.DHW_MORNING_WARMUP_TARGET_C == 0  # default off
    rts.set_setting("DHW_MORNING_WARMUP_TARGET_C", 45)
    assert config.DHW_MORNING_WARMUP_TARGET_C == 45


def test_negative_price_window_over_the_morning_drops_the_row():
    rates = [{"valid_from": _z(_at(D1, 5)), "value_inc_vat": -2.0}]
    rows = dhw_policy.generate_daily_tank_schedule(D, agile_rates=rates)
    assert [r["action_type"] for r in rows] == [
        "tank_warmup", "tank_setback", "tank_negative_boost",
    ]
    assert rows[1]["end_time"] == _z(_at(D1, 13))


def test_legionella_overlap_drops_the_row(monkeypatch):
    monkeypatch.setattr(
        dhw_policy, "_legionella_standoff_window_utc",
        lambda d: (_at(D1, 6), _at(D1, 8)) if d == D1 else None,
    )
    assert _shape(dhw_policy.generate_daily_tank_schedule(D)) == _SINGLE


def test_early_setback_rows_stop_at_the_morning_start():
    row = dhw_policy.build_early_setback_row(D, _at(D, 20, 30))
    assert row["end_time"] == _z(_at(D1, 4))


# --- writer / re-plan / toggling ----------------------------------------------


def _replan(now: datetime):
    """The real LP dispatch (K1 branch) at *now*."""
    from src.scheduler import lp_dispatch
    from src.scheduler.lp_optimizer import LpPlan

    _Clock.current = now
    plan = LpPlan(ok=True, status="Optimal", objective_pence=0.0,
                  peak_threshold_pence=25.0, cheap_threshold_pence=10.0)
    start = now.replace(minute=0, second=0, microsecond=0) + timedelta(
        minutes=30 if now.minute < 30 else 60
    )
    plan.slot_starts_utc = [start + timedelta(minutes=30 * i) for i in range(48)]
    lp_dispatch.write_daikin_from_lp_plan(now.date().isoformat(), plan, forecast=[])


def _rows(plan_date: date | None = None):
    conn = _db.get_connection()
    try:
        got = conn.execute(
            "SELECT * FROM action_schedule WHERE device='daikin' "
            "AND action_type LIKE 'tank%' ORDER BY start_time, id"
        ).fetchall()
    finally:
        conn.close()
    out = [_db._row_action(r) for r in got]
    return [r for r in out if plan_date is None or r["date"] == plan_date.isoformat()]


def _until(end: datetime):
    return [
        (r["action_type"], r["start_time"], r["end_time"], r["date"])
        for r in _rows() if r["start_time"] < _z(end)
    ]


def _fire(now: datetime):
    """Mark every started pending row completed, as the heartbeat would."""
    for r in _rows():
        if r["status"] == "pending" and r["start_time"] <= _z(now):
            _db.mark_action(int(r["id"]), "completed")


_D_ROWS = [
    ("tank_warmup", _z(_at(D, 13)), _z(_at(D, 16)), D.isoformat()),
    ("tank_setback", _z(_at(D, 16)), _z(_at(D1, 4)), D.isoformat()),
    (MORNING, _z(_at(D1, 4)), _z(_at(D1, 7)), D1.isoformat()),
    ("tank_setback", _z(_at(D1, 7)), _z(_at(D1, 13)), D1.isoformat()),
]


def test_replans_across_midnight_keep_one_copy_filed_under_the_firing_day():
    for now in (
        _at(D, 12), _at(D, 18), _at(D1, 0, 30), _at(D1, 3, 55),
        _at(D1, 5, 10), _at(D1, 6, 50), _at(D1, 7, 40),
    ):
        _replan(now)
        _fire(now)
        assert _until(_at(D1, 13)) == _D_ROWS, now
    # The heartbeat reads today's plan_date only.
    assert [r["action_type"] for r in _rows(D1)][:2] == [MORNING, "tank_setback"]


def test_switching_on_mid_cycle_rebounds_the_fired_setback(monkeypatch):
    _off(monkeypatch)
    _replan(_at(D, 12))
    _fire(_at(D, 17))
    _set(monkeypatch, DHW_MORNING_WARMUP_TARGET_C=47)
    for now in (_at(D, 18), _at(D, 19)):
        _replan(now)
        assert _until(_at(D1, 13)) == _D_ROWS


def test_switching_on_after_midnight(monkeypatch):
    _off(monkeypatch)
    _replan(_at(D, 12))
    _fire(_at(D, 17))
    _set(monkeypatch, DHW_MORNING_WARMUP_TARGET_C=47)
    _replan(_at(D1, 0, 30))
    assert _until(_at(D1, 13)) == _D_ROWS


def test_switching_on_after_the_window_leaves_the_live_cycle_alone(monkeypatch):
    _off(monkeypatch)
    _replan(_at(D, 12))
    _fire(_at(D, 17))
    before = _until(_at(D1, 13))
    _set(monkeypatch, DHW_MORNING_WARMUP_TARGET_C=47)
    _replan(_at(D1, 9))
    assert _until(_at(D1, 13)) == before


@pytest.mark.parametrize("off_at", [_at(D, 18), _at(D1, 0, 30)])
def test_switching_off_before_the_window_restores_the_single_setback(monkeypatch, off_at):
    _replan(_at(D, 12))
    _fire(_at(D, 17))
    _off(monkeypatch)
    _replan(off_at)
    assert [(t, s, e) for t, s, e, _ in _until(_at(D1, 13))] == [
        (t, s, e) for t, s, e, *_ in _SINGLE
    ]


def test_switching_off_inside_a_commanded_window_writes_the_setback_back(monkeypatch):
    _replan(_at(D, 12))
    _fire(_at(D1, 4, 5))
    _off(monkeypatch)
    for now in (_at(D1, 5, 10), _at(D1, 5, 40)):
        _replan(now)
        live = [
            r for r in _rows(D1)
            if r["start_time"] <= _z(now) < r["end_time"]
        ]
        assert [(r["action_type"], r["params"]["tank_temp"]) for r in live] == [
            ("tank_setback", 37)
        ]
        assert live[0]["start_time"] == _z(_at(D1, 5, 10))  # no accumulation
        assert live[0]["end_time"] == _z(_at(D1, 13))
    assert not [
        r for r in _rows()
        if r["action_type"] == MORNING and r["end_time"] > _z(_at(D1, 5, 40))
        and r["start_time"] < _z(_at(D1, 13))
    ]


# --- the wire: row -> Daikin write ---------------------------------------------


def _device(tank: float, target: float):
    return SimpleNamespace(
        tank_temperature=tank, tank_target=target, tank_on=True, tank_powerful=False,
        is_on=True, lwt_offset=0.0, lwt_offset_range=None, weather_regulation=True,
        operation_mode="heating", climate_on=True, id="x", model="x",
    )


def _reconcile(monkeypatch, dev, now):
    monkeypatch.setattr(config, "PREFIRE_STATE_MATCH_ENABLED", True)
    monkeypatch.setattr(config, "DAIKIN_VALVE_SETTLE_SECONDS", 0, raising=False)
    client = MagicMock()
    _Clock.current = now
    rows = _db.get_actions_for_plan_date(now.date().isoformat(), device="daikin")
    state_machine._reconcile_daikin_actions(rows, client, dev, now, trigger="test")
    return client


def _temps(client):
    return [c.args[1] for c in client.set_tank_temperature.call_args_list]


def test_morning_row_writes_plain_target_then_setback_writes_37(monkeypatch):
    state_machine._FIRST_APPLIED_SESSION.clear()
    _replan(_at(D, 12))
    _replan(_at(D1, 0, 30))
    dev = _device(tank=42.0, target=37.0)  # inside the reheat differential
    # Sensitivity: the same device and target as an afternoon warmup IS escalated.
    assert state_machine._warmup_deadband_force_reason(
        dev, {"tank_temp": 47, "tank_power": True}, _at(D1, 4, 2),
    ) is not None

    client = _reconcile(monkeypatch, dev, _at(D1, 4, 2))
    assert _temps(client) == [47]
    client.set_tank_powerful.assert_not_called()
    assert not _db.get_action_logs(device="daikin", action="warmup_deadband_force")

    client = _reconcile(monkeypatch, dev, _at(D1, 7, 2))
    assert _temps(client) == [37]
    client.set_tank_powerful.assert_not_called()


def test_scheduled_tank_state_owns_the_morning_window():
    _replan(_at(D, 12))
    _replan(_at(D1, 0, 30))
    params, source, row = state_machine._scheduled_tank_state(_at(D1, 5))
    assert (source, row["action_type"], params["tank_temp"]) == ("schedule", MORNING, 47.0)


# --- LP forecast / bias / simulator --------------------------------------------


def test_forecast_carries_the_morning_lift():
    slots = [_at(D1, 0) + timedelta(minutes=30 * i) for i in range(48)]
    e, temps = dhw_policy.forecast_dhw_load_per_slot(slots)
    assert e[8:14] == pytest.approx([0.45, 0.45, 0.06, 0.06, 0.06, 0.06])
    assert e[7] == e[14] == pytest.approx(0.03)
    assert temps[8:14] == [47.0] * 6
    assert temps[14] == 37.0
    assert dhw_policy._nominal_daily_total_kwh("normal") == pytest.approx(sum(e))
    assert sum(dhw_policy._nominal_bucket_shares("normal").values()) == pytest.approx(1.0)


def test_forecast_skips_the_morning_lift_under_a_paid_window():
    slots = [_at(D1, 0) + timedelta(minutes=30 * i) for i in range(48)]
    prices = [20.0] * 48
    prices[10] = -1.0
    _, temps = dhw_policy.forecast_dhw_load_per_slot(slots, price_line=prices)
    assert temps[8] == 37.0


def test_stale_bucket_factor_cannot_inflate_the_morning(monkeypatch):
    monkeypatch.setattr(config, "DHW_BUCKET_BIAS_ENABLED", True, raising=False)
    monkeypatch.setattr(_db, "get_dhw_bucket_bias", lambda **kw: {2: 3.0, 3: 0.5})
    got = dhw_bias.factors_in_force("normal")
    # renormalisation cancels in the ratio against an unlearned bucket
    assert got[2] / got[0] == pytest.approx(1.0)
    assert got[3] / got[0] == pytest.approx(0.5)


def test_fixed_schedule_simulator_heats_in_the_morning_window():
    from src.dhw.baseline import simulate_fixed_schedule
    from src.dhw.params import resolve_tank_params

    slots = [_at(D1, 0) + timedelta(minutes=30 * i) for i in range(18)]
    kw = dict(
        tank0_c=38.0, p=resolve_tank_params(), t_out_by_slot=[8.0] * 18,
        draw_kwh_by_slot=[0.0] * 18, setback_c=37.0, hysteresis_c=5.5,
    )
    off, _ = simulate_fixed_schedule(slots, TZ, **kw)
    on, _ = simulate_fixed_schedule(
        slots, TZ, extra_windows=dhw_policy.morning_windows_for_slots(slots, "normal"), **kw,
    )
    assert sum(off) == 0
    assert sum(on[8:14]) > 0 and sum(on[:8]) == 0


@pytest.mark.parametrize("value", [30, 39.5, 51, 65])
def test_settings_api_rejects_out_of_range_targets(value):
    from src import runtime_settings as rts

    with pytest.raises(rts.SettingValidationError):
        rts.set_setting("DHW_MORNING_WARMUP_TARGET_C", value)


# --- readers that would otherwise ignore the warmup ----------------------------


def test_cold_tank_alert_waits_for_the_morning_warmup(monkeypatch):
    """At 05:00 the 04-07 warmup is still heating; no page until its last hour."""
    monkeypatch.setattr(config, "MORNING_TANK_COLD_CHECK_ENABLED", True)
    _set(monkeypatch, DHW_MORNING_RESERVE_C=40, DHW_MORNING_RESERVE_START_HOUR=7,
         DHW_MORNING_RESERVE_END_HOUR=9)
    sent = []
    monkeypatch.setattr("src.notifier.notify_morning_tank_cold", lambda **kw: sent.append(kw))
    dev = _device(tank=33.0, target=47.0)
    state_machine._check_morning_tank_cold([], dev, _at(D1, 5, 10), trigger="test")
    assert sent == []
    state_machine._check_morning_tank_cold([], dev, _at(D1, 6, 10), trigger="test")
    assert len(sent) == 1


def test_morning_shower_prediction_sees_the_warmup(monkeypatch):
    from src.analytics import plan_fronts
    from src.dhw.params import resolve_reheat_differential_c, resolve_tank_params

    monkeypatch.setattr(dhw_policy, "read_early_setback", lambda d: None)
    window = SimpleNamespace(start_hour=7.0, end_hour=9.0, floor_c=40.0, label="morning_reserve")
    params = resolve_tank_params()
    _off(monkeypatch)
    off = plan_fronts.predicted_shower_tank(window, D1, "normal", params, TZ, [])
    _set(monkeypatch, DHW_MORNING_WARMUP_TARGET_C=50)
    on = plan_fronts.predicted_shower_tank(window, D1, "normal", params, TZ, [])
    assert on["predicted_tank_c"] == pytest.approx(
        max(off["predicted_tank_c"], 50 - resolve_reheat_differential_c()), abs=0.1,
    )
