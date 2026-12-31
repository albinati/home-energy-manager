// Settings layout (#879 PR 3).
//
// Two visible groups (Conforto, Agua quente) + a small Conta group, then
// Avancado: EVERY other runtime key of src/runtime_settings.py, grouped and
// searchable. The household mode (OPTIMIZATION_PRESET) is controlled on the
// Home (ModeBox); Settings shows it read-only. It stays listed under Avancado
// as a plain select only because the backend-only "guests" value is reachable
// nowhere else.
//
// Pure module (no preact imports): unit-tested with `npm test` and checked
// against the backend registry by tests/test_ui_settings_groups.py.

export interface GroupSpec {
  id: string;
  title: string;
  subtitle: string;
  keys: string[];
}

export interface PlainCopy {
  label: string;
  hint: string;
}

export const VISIBLE_GROUPS: GroupSpec[] = [
  {
    id: "conforto",
    title: "Conforto",
    subtitle: "Como a casa deve ficar. O sistema planeja o aquecimento para respeitar estes limites.",
    keys: [
      "INDOOR_SETPOINT_C",
      "LP_W3_NIGHT_FLOOR_C",
      "LP_W3_PEAK_COAST_DELTA_C",
      "LP_W3_CEILING_C",
      "INDOOR_COMFORT_AGGREGATE",
    ],
  },
  {
    id: "agua-quente",
    title: "Água quente",
    subtitle: "Temperatura do tanque e horários de banho.",
    keys: [
      "DHW_TEMP_NORMAL_C",
      "DHW_TEMP_COMFORT_C",
      "DHW_SHOWER_COMFORT_C",
      "DHW_SHOWER_EVENING_START_HOUR",
      "DHW_SHOWER_EVENING_END_HOUR",
      "DHW_MORNING_WARMUP_TARGET_C",
      "DHW_MORNING_WARMUP_START_HOUR_LOCAL",
      "DHW_MORNING_WARMUP_END_HOUR_LOCAL",
      "DHW_MORNING_RESERVE_C",
      "DHW_MORNING_RESERVE_START_HOUR",
      "DHW_MORNING_RESERVE_END_HOUR",
    ],
  },
  {
    id: "conta",
    title: "Conta",
    subtitle: "",
    keys: ["OCTOPUS_BILLING_CYCLE_DAY"],
  },
];

export const ADVANCED_GROUPS: GroupSpec[] = [
  {
    id: "lwt",
    title: "Aquecimento (LWT)",
    subtitle: "Como o plano chega à bomba de calor Daikin: fonte dos ajustes, modo de descanso e modelo térmico.",
    keys: [
      "DAIKIN_LWT_SOURCE",
      "DAIKIN_LWT_COAST_MODE",
      "LP_W3_EMERGENCY_FLOOR_C",
      "LP_W3_SLACK_TOL_C",
      "LP_W3_MAX_SLACK_SLOTS",
      "LP_COP_LWT_OFFSET_PENALTY_PER_K",
      "LP_W3_EMITTER_TAU_MIN",
      "LP_W3_TAU_H",
      "LP_W3_SPACE_FLOOR_ENABLED",
      "LP_W3_SPACE_FLOOR_FACTOR",
      "LP_W3_SPACE_FLOOR_TRIM_KW_PER_K",
      "LP_W3_SPACE_FLOOR_KW_PER_K",
      "LWT_K_CALIBRATION_ENABLED",
      "LWT_K_CALIBRATION_SHADOW",
      "LWT_K_MAX_STEP_PCT",
      "LWT_K_MIN_DAYS",
      "LP_W3_INTERNAL_GAIN_KW",
      "LP_W3_SOLAR_GAIN_KW_PER_PV_KW",
    ],
  },
  {
    id: "carga-bateria",
    title: "Carga e bateria",
    subtitle: "Previsão de consumo e regras de uso da bateria.",
    keys: [
      "LP_LOAD_SCALE_FACTOR",
      "LP_LOAD_EXPENSIVE_BAND_QUANTILE",
      "LP_RESIDUAL_PROFILE_V3",
      "LP_RESIDUAL_STATISTIC",
      "LP_RESIDUAL_DOW_SHRINK",
      "LP_RESIDUAL_AWAY_HARD_EXCLUDE",
      "LP_PEAK_MARGIN_ENABLED",
      "LP_PEAK_MARGIN_QUANTILE",
      "LP_PEAK_MARGIN_WINDOW_DAYS",
      "LP_PEAK_MARGIN_MAX_KWH",
      "LP_GUESTS_BASE_LOAD_SCALE",
      "LP_VACATION_LOAD_SCALE",
      "LP_POSITIVE_HOLD_ENABLED",
      "LP_INITIAL_SOC_ROLL_FORWARD_ENABLED",
      "LP_INITIAL_TANK_ROLL_FORWARD_ENABLED",
      "LP_POSITIVE_HOLD_MIN_UPLIFT_PENCE",
      "LP_POSITIVE_HOLD_MAX_GROUPS",
      "LP_POSITIVE_HOLD_MIN_SOC_MARGIN_PCT",
      "LP_SOLAR_CHARGE_FOX_MODE",
    ],
  },
  {
    id: "ferias-daikin",
    title: "Férias e Daikin",
    subtitle: "Volta de férias, modo férias da Daikin e se o HEM escreve na bomba. O modo da casa se muda na Casa; o seletor aqui existe só para o modo hóspedes.",
    keys: [
      "OPTIMIZATION_PRESET",
      "VACATION_RETURN_AT",
      "VACATION_RECOVERY_HOURS",
      "VACATION_DAIKIN_HOLIDAY_ENABLED",
      "DAIKIN_HOLIDAY_DETECT_ENABLED",
      "DAIKIN_CONTROL_MODE",
    ],
  },
  {
    id: "dhw-model",
    title: "Modelo da água quente",
    subtitle: "Metas do tanque, janelas de aquecimento e a janela dinâmica.",
    keys: [
      "DHW_TEMP_PV_ABUNDANCE_TARGET_C",
      "DHW_TANK_OVERNIGHT_TARGET_C",
      "DHW_MORNING_RESERVE_HOUR_LOCAL",
      "DHW_TANK_USABLE_FRACTION",
      "DHW_WARMUP_START_HOUR_LOCAL",
      "DHW_SETBACK_START_HOUR_LOCAL",
      "DHW_WARMUP_PRICE_AWARE_ENABLED",
      "DHW_WARMUP_WINDOW_START_LOCAL",
      "DHW_WARMUP_WINDOW_END_LOCAL",
      "DHW_DYNAMIC_WINDOW_ENABLED",
      "DHW_DYNAMIC_BOOST_HOLD_HOURS",
    ],
  },
  {
    id: "dhw-demand",
    title: "Demanda de banho",
    subtitle: "Quantos banhos, quão quentes e com que vazão: define a energia planejada para o tanque.",
    keys: [
      "DHW_SHOWERS_NORMAL_EVENING",
      "DHW_SHOWERS_NORMAL_MORNING_RESERVE",
      "DHW_SHOWERS_EVENING_CAP",
      "DHW_SHOWERS_GUESTS_EVENING_EXTRA_PER_GUEST",
      "DHW_SHOWERS_GUESTS_MORNING_EXTRA_PER_GUEST",
      "DHW_GUEST_COUNT",
      "DHW_SHOWER_DURATION_MIN",
      "DHW_SHOWER_FLOW_LPM",
      "DHW_SHOWER_MIXER_TEMP_C",
      "DHW_SHOWER_COLD_INLET_TEMP_C",
    ],
  },
  {
    id: "legionella",
    title: "Legionella (previsão)",
    subtitle: "O ciclo semanal roda sozinho no firmware da Daikin; estes valores só alimentam a previsão e devem coincidir com a unidade.",
    keys: [
      "DHW_LEGIONELLA_DAY",
      "DHW_LEGIONELLA_HOUR_LOCAL",
      "DHW_LEGIONELLA_DURATION_MIN",
      "DHW_LEGIONELLA_TANK_TARGET_C",
    ],
  },
  {
    id: "auto-tune",
    title: "Ajuste automático (registro)",
    subtitle: "Mudanças automáticas de configuração ficam num registro; uma mudança sua sempre vale e congela a chave. Desligado por padrão.",
    keys: [
      "AUTO_TUNE_ENABLED",
      "AUTO_TUNE_ALLOWLIST",
      "AUTO_TUNE_MANUAL_FREEZE_DAYS",
      "AUTO_TUNE_ROLLBACK_FREEZE_DAYS",
    ],
  },
  {
    id: "schedule",
    title: "Horários e agendador",
    subtitle: "Quando rodam o plano e a telemetria. A mudança vale no próximo reinício do serviço (ou ao gravar a chave sozinha).",
    keys: [
      "LP_PLAN_PUSH_HOUR",
      "LP_PLAN_PUSH_MINUTE",
      "MPC_FORECAST_REFRESH_INTERVAL_MINUTES",
      "PV_TELEMETRY_INTERVAL_MINUTES",
    ],
  },
  {
    id: "terminal-soc",
    title: "Bateria no fim do plano",
    subtitle: "Quanto vale a carga que sobra ao fim das 48 h. Valor maior = o plano guarda mais carga para amanhã.",
    keys: ["LP_SOC_TERMINAL_VALUE_PENCE_PER_KWH", "LP_SOC_FINAL_KWH"],
  },
  {
    id: "calibration",
    title: "Calibração e local",
    subtitle: "Janela de calibração do solar e coordenadas para a previsão do tempo.",
    keys: [
      "PV_CALIBRATION_WINDOW_DAYS",
      "PV_FORECAST_LASTGOOD_ENABLED",
      "PV_FORECAST_LASTGOOD_MAX_AGE_HOURS",
      "WEATHER_LAT",
      "WEATHER_LON",
    ],
  },
  {
    id: "safety",
    title: "Travas de segurança",
    subtitle: "Chaves que travam a escrita de ajustes em lote.",
    keys: ["REQUIRE_SIMULATION_ID"],
  },
];

// Plain-words copy for the keys in the visible groups (replaces the backend
// description, which is written for developers).
export const PLAIN_COPY: Record<string, PlainCopy> = {
  INDOOR_SETPOINT_C: { label: "Temperatura da casa de dia", hint: "A temperatura que a casa deve ter durante o dia." },
  LP_W3_NIGHT_FLOOR_C: { label: "Mínimo à noite", hint: "A casa pode esfriar até aqui durante a noite." },
  LP_W3_PEAK_COAST_DELTA_C: { label: "Quanto pode esfriar no pico", hint: "No pico (faixa mais cara) o piso de conforto é a temperatura do dia menos este valor. 0 = manter a temperatura do dia." },
  LP_W3_CEILING_C: { label: "Máximo (não aquecer acima)", hint: "Acima disto o aquecimento não liga, nem com energia barata." },
  INDOOR_COMFORT_AGGREGATE: { label: "Qual sensor é “a casa”", hint: "mean = média dos cômodos, min = o mais frio, max = o mais quente, ou room:nome para um cômodo só." },
  DHW_TEMP_NORMAL_C: { label: "Temperatura normal do tanque", hint: "Meta do dia a dia, suficiente para os banhos." },
  DHW_TEMP_COMFORT_C: { label: "Meta do tanque quando aquece com energia barata (piso ao aquecer)", hint: "Quando o sistema decide aquecer a água, ela sobe pelo menos até aqui." },
  DHW_SHOWER_COMFORT_C: { label: "Temperatura mínima para o banho da noite", hint: "O tanque deve estar pelo menos assim quente no início dos banhos da noite." },
  DHW_MORNING_RESERVE_C: { label: "Mínimo aceitável de manhã", hint: "Não agenda aquecimento de manhã (para isso, use “Água quente de manhã”). É o mínimo usado no aviso de tanque frio, na previsão dos banhos e para decidir se o aquecimento da tarde precisa de reforço." },
  DHW_SHOWER_EVENING_START_HOUR: { label: "Banhos da noite: começam às", hint: "Hora do dia (0–24) em que os banhos da noite começam." },
  DHW_SHOWER_EVENING_END_HOUR: { label: "Banhos da noite: terminam às", hint: "Hora do dia (0–24) em que os banhos da noite terminam." },
  DHW_MORNING_RESERVE_START_HOUR: { label: "Mínimo aceitável de manhã: a partir das", hint: "Início do período em que o mínimo acima é cobrado. Não agenda aquecimento." },
  DHW_MORNING_RESERVE_END_HOUR: { label: "Mínimo aceitável de manhã: até às", hint: "Fim do período em que o mínimo acima é cobrado. Não agenda aquecimento." },
  DHW_MORNING_WARMUP_TARGET_C: { label: "Água quente de manhã", hint: "Aquece o tanque de madrugada para os banhos da manhã. 0 = desligado; ligado, de 40 a 50. O tanque pode amanhecer até uns 6 °C abaixo da meta, porque a bomba só volta a aquecer quando a diferença passa disso: com 47, entre uns 41 e 47 °C. Vale a partir do próximo replanejamento; se o aquecimento da manhã já começou, a nova meta só vale no dia seguinte." },
  DHW_MORNING_WARMUP_START_HOUR_LOCAL: { label: "Aquecer de manhã: a partir das", hint: "Hora do dia em que o aquecimento da madrugada começa. O padrão, das 4h às 7h, é a faixa barata do Cosy." },
  DHW_MORNING_WARMUP_END_HOUR_LOCAL: { label: "Aquecer de manhã: até às", hint: "Hora do dia em que o tanque volta à temperatura de economia. Precisa ser depois do início. O padrão, das 4h às 7h, é a faixa barata do Cosy." },
  OCTOPUS_BILLING_CYCLE_DAY: { label: "Dia do ciclo de fatura da Octopus", hint: "Dia do mês em que começa cada ciclo da conta (1–28)." },
};

// Friendly labels for the Avancado keys; keys without an entry fall back to
// the raw key (still searchable, description comes from the backend).
export const KEY_LABELS: Record<string, string> = {
  AUTO_TUNE_ENABLED: "Ajuste automático ligado",
  AUTO_TUNE_ALLOWLIST: "Chaves que o ajuste automático pode mexer",
  AUTO_TUNE_MANUAL_FREEZE_DAYS: "Dias sem ajuste automático após mudança sua",
  AUTO_TUNE_ROLLBACK_FREEZE_DAYS: "Dias sem ajuste automático após reversão",
  DAIKIN_LWT_SOURCE: "Fonte dos ajustes da Daikin",
  DAIKIN_LWT_COAST_MODE: "Modo de descanso do aquecimento",
  LP_W3_EMERGENCY_FLOOR_C: "Piso de emergência",
  LP_COP_LWT_OFFSET_PENALTY_PER_K: "Perda de eficiência por grau de reforço",
  LP_W3_EMITTER_TAU_MIN: "Atraso dos radiadores",
  LP_W3_TAU_H: "Constante de tempo da casa (h, 0 = usa o UA fixo)",
  LP_W3_SPACE_FLOOR_ENABLED: "Piso de aquecimento (a Daikin não desliga)",
  LP_W3_SPACE_FLOOR_FACTOR: "Força do piso de aquecimento",
  LP_W3_SPACE_FLOOR_TRIM_KW_PER_K: "Corte por grau de offset no piso (kW/K)",
  LWT_K_CALIBRATION_ENABLED: "Recalibrar o k do aquecimento (kW por grau)",
  LWT_K_CALIBRATION_SHADOW: "Calibração do k em modo sombra (só observa)",
  LP_W3_SPACE_FLOOR_KW_PER_K: "Inclinação do piso de aquecimento (kW/K, 0 = usa o k)",
  LWT_K_MAX_STEP_PCT: "Mudança máxima do k por reajuste (%)",
  LWT_K_MIN_DAYS: "Dias medidos mínimos para recalibrar o k",
  LP_W3_SLACK_TOL_C: "Tolerância abaixo do mínimo de conforto (°C)",
  LP_W3_MAX_SLACK_SLOTS: "Blocos de 30 min permitidos abaixo do mínimo além da tolerância",
  LP_W3_INTERNAL_GAIN_KW: "Calor interno da casa",
  LP_W3_SOLAR_GAIN_KW_PER_PV_KW: "Ganho solar por kW de painel",
  LP_LOAD_SCALE_FACTOR: "Fator da previsão de consumo",
  LP_LOAD_EXPENSIVE_BAND_QUANTILE: "Folga da previsão nas faixas caras",
  LP_RESIDUAL_PROFILE_V3: "Previsão de consumo v3 (bomba de calor medida)",
  LP_RESIDUAL_STATISTIC: "Estatística da previsão de consumo",
  LP_RESIDUAL_DOW_SHRINK: "Peso do dia da semana na previsão",
  LP_RESIDUAL_AWAY_HARD_EXCLUDE: "Ignorar dias fora de casa no histórico",
  LP_PEAK_MARGIN_ENABLED: "Margem de consumo no pico (16-19)",
  LP_PEAK_MARGIN_QUANTILE: "Cobertura da margem no pico",
  LP_PEAK_MARGIN_WINDOW_DAYS: "Dias de histórico da margem no pico",
  LP_PEAK_MARGIN_MAX_KWH: "Margem máxima no pico (kWh)",
  LP_GUESTS_BASE_LOAD_SCALE: "Consumo base com hóspedes",
  LP_VACATION_LOAD_SCALE: "Consumo da casa em férias",
  LP_POSITIVE_HOLD_ENABLED: "Segurar bateria em preço positivo",
  LP_INITIAL_SOC_ROLL_FORWARD_ENABLED: "Projetar a bateria até o início do plano",
  LP_INITIAL_TANK_ROLL_FORWARD_ENABLED: "Projetar o boiler em aquecimento até o início do plano",
  LP_POSITIVE_HOLD_MIN_UPLIFT_PENCE: "Ganho mínimo para segurar",
  LP_POSITIVE_HOLD_MAX_GROUPS: "Máximo de blocos de retenção",
  LP_POSITIVE_HOLD_MIN_SOC_MARGIN_PCT: "Margem mínima de bateria",
  LP_SOLAR_CHARGE_FOX_MODE: "Modo da Fox ao carregar com sol",
  OPTIMIZATION_PRESET: "Modo da casa",
  VACATION_RETURN_AT: "Volta das férias (ex. 2026-11-07T18:00)",
  VACATION_RECOVERY_HOURS: "Antecedência para religar o aquecimento",
  VACATION_DAIKIN_HOLIDAY_ENABLED: "Usar modo férias da Daikin",
  DAIKIN_HOLIDAY_DETECT_ENABLED: "Detectar modo férias ligado na Daikin",
  DAIKIN_CONTROL_MODE: "HEM controla a Daikin?",
  DHW_TEMP_PV_ABUNDANCE_TARGET_C: "Teto do tanque com sol sobrando",
  DHW_TANK_OVERNIGHT_TARGET_C: "Meta do tanque na madrugada",
  DHW_SHOWER_COMFORT_C: "Temperatura mínima para o banho",
  DHW_MORNING_RESERVE_C: "Temperatura da reserva da manhã",
  DHW_MORNING_RESERVE_HOUR_LOCAL: "Hora da reserva da manhã",
  DHW_TANK_USABLE_FRACTION: "Fração útil do tanque",
  DHW_WARMUP_START_HOUR_LOCAL: "Início do aquecimento do tanque",
  DHW_SETBACK_START_HOUR_LOCAL: "Início da redução do tanque",
  DHW_WARMUP_PRICE_AWARE_ENABLED: "Aquecer o tanque seguindo o preço",
  DHW_WARMUP_WINDOW_START_LOCAL: "Janela de aquecimento: início",
  DHW_WARMUP_WINDOW_END_LOCAL: "Janela de aquecimento: fim",
  DHW_DYNAMIC_WINDOW_ENABLED: "Janela dinâmica do tanque",
  DHW_DYNAMIC_BOOST_HOLD_HOURS: "Horas de reforço mantido",
  DHW_SHOWERS_NORMAL_EVENING: "Banhos à noite (normal)",
  DHW_SHOWERS_NORMAL_MORNING_RESERVE: "Banhos de manhã (normal)",
  DHW_SHOWERS_EVENING_CAP: "Máximo de banhos à noite",
  DHW_SHOWERS_GUESTS_EVENING_EXTRA_PER_GUEST: "Banhos extras à noite por hóspede",
  DHW_SHOWERS_GUESTS_MORNING_EXTRA_PER_GUEST: "Banhos extras de manhã por hóspede",
  DHW_GUEST_COUNT: "Número de hóspedes",
  DHW_SHOWER_DURATION_MIN: "Duração do banho",
  DHW_SHOWER_FLOW_LPM: "Vazão do chuveiro",
  DHW_SHOWER_MIXER_TEMP_C: "Temperatura da mistura no chuveiro",
  DHW_SHOWER_COLD_INLET_TEMP_C: "Temperatura da água fria de entrada",
  DHW_LEGIONELLA_DAY: "Legionella: dia da semana",
  DHW_LEGIONELLA_HOUR_LOCAL: "Legionella: hora de início",
  DHW_LEGIONELLA_DURATION_MIN: "Legionella: duração",
  DHW_LEGIONELLA_TANK_TARGET_C: "Legionella: temperatura do tanque",
  REQUIRE_SIMULATION_ID: "Exigir simulação antes de aplicar em lote",
  LP_PLAN_PUSH_HOUR: "Envio do plano: hora (UTC)",
  LP_PLAN_PUSH_MINUTE: "Envio do plano: minuto (UTC)",
  MPC_FORECAST_REFRESH_INTERVAL_MINUTES: "Atualização da previsão",
  PV_TELEMETRY_INTERVAL_MINUTES: "Intervalo da telemetria solar",
  PV_CALIBRATION_WINDOW_DAYS: "Janela de calibração solar",
  PV_FORECAST_LASTGOOD_ENABLED: "Reusar a última previsão solar boa se a fonte falhar",
  PV_FORECAST_LASTGOOD_MAX_AGE_HOURS: "Idade máxima da última previsão solar boa (h)",
  WEATHER_LAT: "Latitude do local",
  WEATHER_LON: "Longitude do local",
  LP_SOC_TERMINAL_VALUE_PENCE_PER_KWH: "Valor da bateria no fim do plano",
  LP_SOC_FINAL_KWH: "Meta de bateria no fim do plano",
};

export function labelFor(key: string): string {
  return PLAIN_COPY[key]?.label || KEY_LABELS[key] || key;
}

export const ALL_GROUPS: GroupSpec[] = [...VISIBLE_GROUPS, ...ADVANCED_GROUPS];

/** test helpers: every key placed in some group (visible or advanced). */
export function listedKeys(): string[] {
  return ALL_GROUPS.flatMap((g) => g.keys);
}

/** test helpers: registry keys that no group lists. */
export function unlistedKeys(registryKeys: string[]): string[] {
  const seen = new Set(listedKeys());
  return registryKeys.filter((k) => !seen.has(k));
}

/** test helpers: keys listed in more than one place (a bug: edits would be ambiguous). */
export function duplicateKeys(): string[] {
  const seen = new Set<string>();
  const dup = new Set<string>();
  for (const k of listedKeys()) (seen.has(k) ? dup : seen).add(k);
  return [...dup];
}

export interface SearchableSpec {
  key: string;
  description?: string;
}

/** Normalise for matching: lower-case, no accents. */
export function norm(s: string): string {
  return s.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();
}

/**
 * Advanced groups filtered by a free-text query over key, label, description
 * and group title (every whitespace-separated term must match). An empty query
 * keeps everything. Groups with no matching key are dropped. Keys absent from
 * `specs` (backend older than the UI) are skipped.
 */
export function filterAdvanced(
  groups: GroupSpec[],
  specs: Map<string, SearchableSpec>,
  query: string,
): GroupSpec[] {
  const terms = norm(query).split(/\s+/).filter(Boolean);
  const out: GroupSpec[] = [];
  for (const g of groups) {
    const keys = g.keys.filter((k) => {
      const spec = specs.get(k);
      if (!spec) return false;
      if (terms.length === 0) return true;
      const hay = norm(`${k} ${labelFor(k)} ${spec.description ?? ""} ${g.title}`);
      return terms.every((t) => hay.includes(t));
    });
    if (keys.length > 0) out.push({ ...g, keys });
  }
  return out;
}

export function unitFor(key: string): string {
  if (key.endsWith("_C")) return "°C";
  if (key.endsWith("_KWH")) return "kWh";
  if (key.endsWith("_MIN") || key.endsWith("_MINUTES")) return "min";
  if (key.endsWith("_MINUTE")) return "";
  if (key.endsWith("_HOUR") || key.endsWith("_HOUR_LOCAL") || key.endsWith("_HOURS")) return "h";
  if (key.endsWith("_LPM")) return "L/min";
  if (key.endsWith("_PENCE_PER_KWH")) return "p/kWh";
  if (key.endsWith("_DAYS")) return "d";
  if (key.endsWith("_DAY")) return "";
  if (key.endsWith("_FRACTION") || key.endsWith("_PERCENT")) return "";
  return "";
}

const TZ_SUFFIX = /(Z|[+-]\d\d:?\d\d)$/i;

/**
 * "Normal" / "Férias até dom 12:00" for the read-only mode line. A naive ISO
 * return time (what VACATION_RETURN_AT stores) is local wall-clock and is shown
 * exactly as typed; an offset-carrying one is rendered in `tz`.
 * `travel`/`away` alias to vacation.
 */
export function modeLine(preset: unknown, returnAt: unknown, tz = "Europe/London"): string {
  const p = String(preset ?? "").toLowerCase();
  if (p === "guests") return "Hóspedes";
  if (!["vacation", "travel", "away"].includes(p)) return "Normal";
  const raw = String(returnAt ?? "").trim();
  if (!raw) return "Férias";
  const naive = !TZ_SUFFIX.test(raw);
  const d = new Date((naive ? raw + "Z" : raw).toUpperCase());
  if (Number.isNaN(d.getTime())) return "Férias";
  const fmt = new Intl.DateTimeFormat("pt-BR", {
    weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
    hour12: false, timeZone: naive ? "UTC" : tz,
  });
  return `Férias até ${fmt.format(d).replace(/,/g, "")}`;
}

// ---- enums, danger notes, error copy (#883 review) ------------------------

/** Display labels for enum values; the raw value is what gets sent. */
export const ENUM_LABELS: Record<string, Record<string, string>> = {
  OPTIMIZATION_PRESET: { normal: "Normal", guests: "Hóspedes", vacation: "Férias" },
};

export function enumLabel(key: string, value: string): string {
  return ENUM_LABELS[key]?.[value] ?? value;
}

/** A `true`/`false` enum is a switch, not a select. */
export function isBoolEnum(options: readonly string[] | null | undefined): boolean {
  return !!options && options.length === 2 && options.includes("true") && options.includes("false");
}

/** Keys that need a visible warning under the field. */
export const DANGER: Record<string, string> = {
  AUTO_TUNE_ENABLED: "Ligado: o sistema passa a mudar sozinho configurações de conforto e água quente (uma por vez, com reversão automática). Suas mudanças manuais sempre vencem.",
  DAIKIN_CONTROL_MODE: "passive = o HEM para de escrever na Daikin (a bomba segue a curva dela).",
  OPTIMIZATION_PRESET: "Muda toda a política da casa. O normal é trocar o modo na Casa; aqui existe só para hóspedes.",
  REQUIRE_SIMULATION_ID: "Ligado: exige simulação antes de qualquer escrita, inclusive scripts e MCP. Desligar abre mão dessa trava.",
};

/** pt-BR sentences for the backend's simulation safety flags. */
export const SAFETY_FLAG_COPY: Record<string, string> = {
  disables_daikin_writes: "O HEM deixa de escrever na Daikin.",
  enables_daikin_writes: "O HEM passa a escrever na Daikin.",
  starts_daikin_holiday_and_schedules_recovery: "Liga o modo férias da Daikin e agenda a volta do aquecimento.",
  ends_vacation_and_runs_recovery_now: "Encerra as férias e religa o aquecimento agora.",
  no_cached_device: "Sem leitura recente da Daikin.",
  plans_will_apply_without_review: "Os planos passam a ser aplicados sem revisão.",
  takes_effect_on_next_solve: "Vale a partir do próximo plano.",
  overrides_active_lp_dispatch_until_next_solve: "Substitui o plano ativo até o próximo plano.",
};

export function safetyFlagText(flag: string): string {
  return SAFETY_FLAG_COPY[flag] ?? flag.replace(/_/g, " ");
}

/** The backend's generic per-key summary adds nothing over the before/after chips. */
export function isGenericSummary(summary: string | undefined, key: string): boolean {
  return !summary || new RegExp(`^Change setting ${key}\\b`).test(summary);
}

export interface ApiErrorInfo {
  message: string;
  /** Per-key failures of a 409 BatchPartialFailure: key -> message. */
  byKey: Record<string, string>;
}

/** Turn an HemApiError body (FastAPI `{detail}`) into plain pt-BR for toasts/fields. */
export function parseApiError(body: string | undefined, fallback: string): ApiErrorInfo {
  const byKey: Record<string, string> = {};
  let detail: unknown;
  try { detail = (JSON.parse(body || "") as { detail?: unknown }).detail; } catch { detail = body; }
  let message = "";
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const d = detail as { error?: string; message?: string; results?: { key: string; ok: boolean; error?: string }[] };
    for (const r of d.results ?? []) if (!r.ok) byKey[r.key] = friendlyError(r.error ?? "");
    message = d.error === "SimulationExpired" ? "A simulação expirou."
      : d.error === "SimulationIdRequired" ? "É preciso simular antes de aplicar."
      : d.error === "BatchPartialFailure" ? "Alguns ajustes não foram aplicados; os anteriores foram desfeitos."
      : friendlyError(d.message ?? d.error ?? "");
  } else if (Array.isArray(detail)) {
    message = detail.map((x) => friendlyError(String((x as { msg?: string }).msg ?? x))).join("; ");
  } else if (typeof detail === "string") {
    message = friendlyError(detail);
  }
  return { message: message || fallback, byKey };
}

export function friendlyError(msg: string): string {
  if (/VACATION_RETURN_AT/.test(msg) && /requir/i.test(msg)) return "Férias exige data de volta (defina na Casa).";
  if (/^DHW_MORNING_WARMUP_(START|END)_HOUR_LOCAL .* must be (before|after) /.test(msg)) return "O início precisa ser antes do fim.";
  if (/^DHW_MORNING_WARMUP_TARGET_C: .* must be 0/.test(msg)) return "Use 0 (desligado) ou de 40 a 50 °C.";
  return msg;
}
