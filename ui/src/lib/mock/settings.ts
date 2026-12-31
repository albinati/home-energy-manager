import type { ApplyBatchResponse, SettingSpec, SettingsList, SimulateBatchResponse } from "../types";

// Dev-only fixture for GET /api/v1/settings and the batch endpoints, reachable
// ONLY via `?mock=1` on /settings (see routes/settings.tsx). Mutable, so the
// simulate -> apply flow can be exercised without a backend.
const s = (
  key: string, type: SettingSpec["type"], value: SettingSpec["value"], def: SettingSpec["value"],
  extra: Partial<SettingSpec> = {},
): SettingSpec => ({ key, type, value, default: def, description: "", overridden: value !== def, ...extra });

const SPECS: SettingSpec[] = [
  s("INDOOR_SETPOINT_C", "float", 20.5, 21, { min: 17, max: 23 }),
  s("LP_W3_NIGHT_FLOOR_C", "float", 20, 18, { min: 15, max: 21 }),
  s("LP_W3_PEAK_COAST_DELTA_C", "float", 0, 1, { min: 0, max: 3 }),
  s("LP_W3_CEILING_C", "float", 21, 23, { min: 19, max: 25 }),
  s("INDOOR_COMFORT_AGGREGATE", "str", "mean", "mean"),
  s("DHW_TEMP_NORMAL_C", "float", 47, 45, { min: 40, max: 55 }),
  s("DHW_TEMP_COMFORT_C", "float", 48, 48, { min: 40, max: 55 }),
  s("DHW_SHOWER_COMFORT_C", "float", 43, 43, { min: 35, max: 50 }),
  s("DHW_SHOWER_EVENING_START_HOUR", "int", 20, 20, { min: 0, max: 24 }),
  s("DHW_SHOWER_EVENING_END_HOUR", "int", 22, 22, { min: 0, max: 24 }),
  s("DHW_MORNING_WARMUP_TARGET_C", "float", 47, 0, { min: 0 }),
  s("DHW_MORNING_WARMUP_START_HOUR_LOCAL", "int", 4, 4, { min: 0, max: 11 }),
  s("DHW_MORNING_WARMUP_END_HOUR_LOCAL", "int", 7, 7, { min: 1, max: 12 }),
  s("DHW_MORNING_RESERVE_C", "float", 40, 40, { min: 30, max: 50 }),
  s("DHW_MORNING_RESERVE_START_HOUR", "int", 7, 7, { min: 0, max: 24 }),
  s("DHW_MORNING_RESERVE_END_HOUR", "int", 9, 9, { min: 0, max: 24 }),
  s("OCTOPUS_BILLING_CYCLE_DAY", "int", 1, 1, { min: 1, max: 28 }),
  s("OPTIMIZATION_PRESET", "str", "normal", "normal", { enum: ["normal", "guests", "vacation"] }),
  s("DAIKIN_CONTROL_MODE", "str", "active", "passive", { enum: ["passive", "active"] }),
  s("LP_W3_TAU_H", "float", 55, 0, { description: "House loss time constant, hours (0 = pinned UA)." }),
  s("LP_W3_EMERGENCY_FLOOR_C", "float", 19.5, 19.5, { min: 14, max: 21, description: "Room temperature below which an emergency replan is raised." }),
  s("REQUIRE_SIMULATION_ID", "str", "false", "false", { enum: ["true", "false"] }),
];

export const mockSettings = (): SettingsList => ({ settings: SPECS.map((x) => ({ ...x })) });

export function mockSimulate(changes: Record<string, unknown>): SimulateBatchResponse {
  const current = (k: string) => SPECS.find((x) => x.key === k)?.value;
  return {
    action: "settings.batch",
    before: Object.fromEntries(Object.keys(changes).map((k) => [k, current(k)])),
    after: changes,
    safety_flags: ["takes_effect_on_next_solve"],
    human_summary: "",
    simulation_id: "mock",
    expires_at_epoch: 0,
    sub_actions: Object.entries(changes).map(([key, v]) => ({
      key, action: `setting.${key}`, before: { [key]: current(key) }, after: { [key]: v },
      safety_flags: [], human_summary: "",
    })),
  };
}

export function mockApply(changes: Record<string, unknown>): ApplyBatchResponse {
  for (const [k, v] of Object.entries(changes)) {
    const spec = SPECS.find((x) => x.key === k);
    if (spec) { spec.value = v as SettingSpec["value"]; spec.overridden = spec.value !== spec.default; }
  }
  return { results: Object.keys(changes).map((key) => ({ key, ok: true })) } as unknown as ApplyBatchResponse;
}
