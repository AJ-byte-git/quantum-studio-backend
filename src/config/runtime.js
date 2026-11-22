/**
 * Runtime knobs read from the environment: timeouts and the Gemini pacing overrides.
 *
 * Every variable is optional; an unset or empty one keeps today's default. A set one must be a positive
 * integer within [min, max], or the API refuses to start (`validateRuntimeConfig()` at boot, like the
 * required variables in index.js). The values are read once, on first use, and cached.
 *
 * Layering rule: runner timeout < Node timeout < extension timeout. At start-up the API reads
 * the runner's own timeouts from its `/health` (`limits`) and warns when a Node timeout is not longer
 * (`checkRunnerLayering()`). `/health` here reports the effective `extractMs`/`analyzeMs`, so the extension can
 * do the same check against its own settings.
 */

/** name → [default, min, max, what it is]. Defaults are the values that applied before these variables existed. */
export const RUNTIME_KNOBS = Object.freeze({
  EXTRACT_TIMEOUT_MS: [8_000, 1_000, 120_000, 'API → runner, /api/circuit/extract (runner EXEC_TIMEOUT is 5 s)'],
  ANALYZE_TIMEOUT_MS: [25_000, 1_000, 600_000, 'API → runner, every analysis op and /devices (runner ANALYZE_TIMEOUT is 20 s)'],
  AGENT_TIMEOUT_MS: [120_000, 10_000, 1_800_000, 'wall-clock cap of one Agent-mode run'],
  GEMINI_TIMEOUT_MS: [30_000, 1_000, 300_000, 'one Gemini request (Ask and Agent)'],
  GEMINI_RPM_FLASH_LITE: [15, 1, 10_000, 'assumed Gemini requests per minute for Flash-Lite models (Agent pacing)'],
  GEMINI_RPM_OTHER: [5, 1, 10_000, 'assumed Gemini requests per minute for every other model (Agent pacing)'],
});

/**
 * Parses the knobs from `env`. Returns `{ values, errors }`: `values` maps each name to its effective number
 * (the default where unset or invalid); `errors` lists the invalid ones.
 */
export function parseRuntimeConfig(env = process.env) {
  const values = {};
  const errors = [];
  for (const [name, [def, min, max]] of Object.entries(RUNTIME_KNOBS)) {
    const raw = env[name];
    if (raw === undefined || String(raw).trim() === '') {
      values[name] = def;
      continue;
    }
    const text = String(raw).trim();
    const n = /^\d+$/.test(text) ? Number(text) : NaN;
    if (!Number.isSafeInteger(n) || n < min || n > max) {
      errors.push(`${name} must be a whole number from ${min} to ${max} (got "${text.slice(0, 40)}")`);
      values[name] = def;
      continue;
    }
    values[name] = n;
  }
  return { values, errors };
}

let cached = null;

/** The effective values (camelCase), read from `process.env` once. */
export function runtimeConfig() {
  if (!cached) {
    const { values } = parseRuntimeConfig(process.env);
    cached = Object.freeze({
      extractTimeoutMs: values.EXTRACT_TIMEOUT_MS,
      analyzeTimeoutMs: values.ANALYZE_TIMEOUT_MS,
      agentTimeoutMs: values.AGENT_TIMEOUT_MS,
      geminiTimeoutMs: values.GEMINI_TIMEOUT_MS,
      geminiRpmFlashLite: values.GEMINI_RPM_FLASH_LITE,
      geminiRpmOther: values.GEMINI_RPM_OTHER,
    });
  }
  return cached;
}

/** Tests only: forget the cached values. */
export function resetRuntimeConfigForTests() {
  cached = null;
}

/** Boot check: throws on any invalid knob; returns the effective values otherwise. */
export function validateRuntimeConfig(env = process.env) {
  const { errors } = parseRuntimeConfig(env);
  if (errors.length > 0) throw new Error(`Invalid environment: ${errors.join('; ')}`);
  return runtimeConfig();
}

/** The one start-up log line (no secrets: numbers only). */
export function describeRuntimeConfig(cfg = runtimeConfig()) {
  return `[config] Timeouts: extract ${cfg.extractTimeoutMs} ms, analyze ${cfg.analyzeTimeoutMs} ms, `
    + `agent ${cfg.agentTimeoutMs} ms, gemini ${cfg.geminiTimeoutMs} ms; `
    + `Gemini pacing: flash-lite ${cfg.geminiRpmFlashLite}/min, other ${cfg.geminiRpmOther}/min`;
}

/**
 * Compares the Node timeouts with the runner's (from its `/health` → `limits`). Returns warning strings (empty when
 * the rule holds). `limits` null/undefined (an older runner, or not reachable) → one note naming the pairing.
 */
export function layeringWarnings(cfg, limits) {
  const pairs = [
    ['EXTRACT_TIMEOUT_MS', cfg.extractTimeoutMs, 'EXEC_TIMEOUT', limits?.execTimeoutS],
    ['ANALYZE_TIMEOUT_MS', cfg.analyzeTimeoutMs, 'ANALYZE_TIMEOUT', limits?.analyzeTimeoutS],
  ];
  if (!limits || pairs.some(([, , , s]) => !Number.isFinite(s))) {
    return ['[config] Could not read the runner\'s timeouts from its /health; keep EXTRACT_TIMEOUT_MS above the runner\'s '
      + 'EXEC_TIMEOUT (default 5 s) and ANALYZE_TIMEOUT_MS above its ANALYZE_TIMEOUT (default 20 s).'];
  }
  const out = [];
  for (const [nodeName, nodeMs, runnerName, runnerS] of pairs) {
    if (nodeMs <= runnerS * 1000) {
      out.push(`[config] WARNING: ${nodeName} (${nodeMs} ms) is not longer than the runner's ${runnerName} (${runnerS} s). `
        + 'Requests will end with RUNNER_TIMEOUT before the runner can report its own timeout. Keep runner < API < extension.');
    }
  }
  return out;
}

/** Start-up check (non-blocking): fetches the runner's `/health` and logs the layering warnings. */
export async function checkRunnerLayering({ runnerUrl = process.env.QISKIT_RUNNER_URL || 'http://localhost:5001', fetchImpl = fetch, log = console, cfg = runtimeConfig() } = {}) {
  let limits = null;
  try {
    const res = await fetchImpl(`${runnerUrl}/health`, { signal: AbortSignal.timeout(5_000) });
    if (res.ok) limits = (await res.json())?.limits ?? null;
  } catch {
    limits = null;
  }
  const warnings = layeringWarnings(cfg, limits);
  for (const w of warnings) log.warn(w);
  return warnings;
}
