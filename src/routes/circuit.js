import express from 'express';
import { protect } from '../middleware/auth.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import { extractLimiter, analyzeLimiter, interactiveLimiter } from '../middleware/rateLimit.js';
import { callRunner } from '../services/qiskitRunner.js';

/**
 * Circuit endpoints (spec §12). Every route: protect → rate limiter → handler.
 * The handler validates the body, then proxies to the qiskit-runner. The
 * runner validates again (defence in depth).
 */
const router = express.Router();

const MAX_CODE_CHARS = 100_000;
const MAX_SHOTS = 100_000;
const MAX_PARAMETER_VALUES = 1_000;     // `parameterValues` entries (V2-F1; every analysis op since V2-F4)
const MAX_PARAMETER_NAME_CHARS = 200;
const MAX_OBSERVABLE_CHARS = 1_000;     // /observable, /sweep `observable` (V2-F4)
const MIN_SWEEP_POINTS = 2;
const MAX_SWEEP_POINTS = 50;
const NOISE_MODELS = ['depolarizing', 'bit_flip', 'phase_flip', 'thermal_relaxation', 'readout'];
const CIRCUIT_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

const EXTRACT_TIMEOUT_MS = 8_000;   // runner subprocess limit is 5s
const ANALYZE_TIMEOUT_MS = 25_000;  // runner subprocess limit is 20s

// ── Validators ──────────────────────────────────────────────────────────────

const invalid = (message) => new AppError(message, 400, 'VALIDATION_ERROR');

function bodyOf(req) {
  const body = req.body;
  if (body === null || typeof body !== 'object' || Array.isArray(body)) {
    throw invalid('Request body must be a JSON object.');
  }
  return body;
}

function requireCode(body) {
  const { code } = body;
  if (typeof code !== 'string' || code.length === 0) {
    throw invalid('`code` is required and must be a non-empty string.');
  }
  // Count code points (as the Python runner does), not UTF-16 units.
  // Only needed when the UTF-16 length is over the limit.
  if (code.length > MAX_CODE_CHARS && [...code].length > MAX_CODE_CHARS) {
    throw new AppError(
      `Code too large (over ${MAX_CODE_CHARS.toLocaleString('en-US')} characters). Reduce the file size.`,
      413,
      'PAYLOAD_TOO_LARGE',
    );
  }
  return code;
}

function requireCircuitName(body, field = 'circuit') {
  const name = body[field];
  if (typeof name !== 'string' || !CIRCUIT_NAME_RE.test(name)) {
    throw invalid(`\`${field}\` is required and must be a Python variable name.`);
  }
  return name;
}

function intInRange(body, field, min, max, defaultValue) {
  const value = body[field];
  if (value === undefined || value === null) {
    if (defaultValue === undefined) throw invalid(`\`${field}\` is required.`);
    return defaultValue;
  }
  if (!Number.isInteger(value) || value < min || value > max) {
    throw invalid(
      `\`${field}\` must be an integer from ${min.toLocaleString('en-US')} to ${max.toLocaleString('en-US')}.`,
    );
  }
  return value;
}

function numberInRange(body, field, min, max) {
  const value = body[field];
  if (typeof value !== 'number' || !Number.isFinite(value) || value < min || value > max) {
    throw invalid(`\`${field}\` must be a number from ${min} to ${max}.`);
  }
  return value;
}

function oneOf(body, field, options) {
  const value = body[field];
  if (!options.includes(value)) {
    throw invalid(`\`${field}\` must be one of: ${options.join(', ')}.`);
  }
  return value;
}

/** Optional integer seed. Safe integers only, so the value survives JSON round trips exactly. */
function optionalSeed(body) {
  const { seed } = body;
  if (seed === undefined || seed === null) return undefined;
  if (!Number.isSafeInteger(seed)) throw invalid('`seed` must be an integer.');
  return seed;
}

const withSeed = (payload, seed) => (seed === undefined ? payload : { ...payload, seed });

/**
 * Optional `parameterValues` (V2-F1, every analysis op since V2-F4):
 * `{ "<parameter name>": number }`. The runner binds them (one shared binder);
 * a circuit with a parameter that has no value gets 422 UNBOUND_PARAMETERS.
 */
function optionalParameterValues(body) {
  const values = body.parameterValues;
  if (values === undefined || values === null) return undefined;
  const message = '`parameterValues` must be an object mapping parameter names to numbers '
    + `(at most ${MAX_PARAMETER_VALUES.toLocaleString('en-US')}).`;
  if (typeof values !== 'object' || Array.isArray(values)) throw invalid(message);
  const entries = Object.entries(values);
  if (entries.length > MAX_PARAMETER_VALUES) throw invalid(message);
  for (const [name, value] of entries) {
    // Code points, as the runner counts them.
    const length = [...name].length;
    if (length === 0 || length > MAX_PARAMETER_NAME_CHARS || typeof value !== 'number' || !Number.isFinite(value)) {
      throw invalid(message);
    }
  }
  return values;
}

const withParameterValues = (payload, values) => (values === undefined ? payload : { ...payload, parameterValues: values });

/** `observable` (V2-F4): a non-empty string of at most 1,000 characters; the runner owns the syntax rules. */
function requireObservable(body) {
  const { observable } = body;
  if (typeof observable !== 'string' || observable.trim().length === 0) {
    throw invalid('`observable` is required, e.g. "ZZ" or "Z0 Z1".');
  }
  const length = observable.length > MAX_OBSERVABLE_CHARS ? [...observable].length : observable.length;
  if (length > MAX_OBSERVABLE_CHARS) {
    throw invalid(`\`observable\` is too long (${length.toLocaleString('en-US')} characters; the limit is ${MAX_OBSERVABLE_CHARS.toLocaleString('en-US')}).`);
  }
  return observable;
}

function requireSweep(body) {
  const { parameter, start, stop } = body;
  const length = typeof parameter === 'string' ? [...parameter].length : 0;
  if (length === 0 || length > MAX_PARAMETER_NAME_CHARS) {
    throw invalid('`parameter` is required: the name of the parameter to sweep.');
  }
  if (typeof start !== 'number' || !Number.isFinite(start) || typeof stop !== 'number' || !Number.isFinite(stop)) {
    throw invalid('`start` and `stop` must be finite numbers.');
  }
  if (start === stop) throw invalid('`start` and `stop` must differ.');
  const points = intInRange(body, 'points', MIN_SWEEP_POINTS, MAX_SWEEP_POINTS);
  return { parameter, start, stop, points };
}

// ── Routes ──────────────────────────────────────────────────────────────────

/**
 * POST /api/circuit/extract — spec §12.3
 * Body: { code }. The runner's response body passes through unchanged.
 */
router.post('/extract', protect, extractLimiter, catchAsync(async (req, res) => {
  const code = requireCode(bodyOf(req));
  const data = await callRunner('/extract', { code }, { timeoutMs: EXTRACT_TIMEOUT_MS, res });
  res.json(data);
}));

/**
 * Analysis routes — spec §12.4–§12.7, plus `/inspect` (V2 spec §4), `/observable`,
 * `/sweep` (V2 spec §7) and `/equivalence` (V2 spec §9). Each
 * `build` validates the body and returns the runner payload with defaults
 * applied. They share the analysis timeout; `/inspect` and `/observable` have their own rate-limit
 * bucket (120/min), the others share 30/min.
 */
const ANALYSIS_ROUTES = {
  // §12.4 { code, circuit, shots = 1000, seed? }
  '/simulate': (body) => withSeed({
    code: requireCode(body),
    circuit: requireCircuitName(body),
    shots: intInRange(body, 'shots', 1, MAX_SHOTS, 1000),
  }, optionalSeed(body)),

  // §12.5 { code, circuit }
  '/statevector': (body) => ({
    code: requireCode(body),
    circuit: requireCircuitName(body),
  }),

  // §12.6 { code, circuit, model, p, shots = 1000, seed? }
  '/noise': (body) => withSeed({
    code: requireCode(body),
    circuit: requireCircuitName(body),
    model: oneOf(body, 'model', NOISE_MODELS),
    p: numberInRange(body, 'p', 0, 0.5),
    shots: intInRange(body, 'shots', 1, MAX_SHOTS, 1000),
  }, optionalSeed(body)),

  // §12.7 { code, circuit, level = 2 }
  '/optimize': (body) => ({
    code: requireCode(body),
    circuit: requireCircuitName(body),
    level: intInRange(body, 'level', 0, 3, 2),
  }),

  // V2 spec §4.3 (F1, State Inspector) { code, circuit }
  '/inspect': (body) => ({
    code: requireCode(body),
    circuit: requireCircuitName(body),
  }),

  // V2 spec §7 (F4) { code, circuit, observable }: ⟨O⟩ of a Pauli observable (exact, ideal)
  '/observable': (body) => ({
    code: requireCode(body),
    circuit: requireCircuitName(body),
    observable: requireObservable(body),
  }),

  // V2 spec §7 (F4) { code, circuit, observable, parameter, start, stop, points }: ⟨O⟩ against one parameter
  '/sweep': (body) => ({
    code: requireCode(body),
    circuit: requireCircuitName(body),
    observable: requireObservable(body),
    ...requireSweep(body),
  }),

  // V2 spec §9 (F6) { code, circuitA, circuitB }: do two circuits do the same thing? (exact, ≤ 10 qubits;
  // the shared analysis bucket, not the interactive one: it is a heavy op that only runs on Check)
  '/equivalence': (body) => ({
    code: requireCode(body),
    circuitA: requireCircuitName(body, 'circuitA'),
    circuitB: requireCircuitName(body, 'circuitB'),
  }),
};

// The two routes the extension re-runs by itself while a slider moves have their own, larger bucket.
const INTERACTIVE_ROUTES = new Set(['/inspect', '/observable']);

for (const [path, build] of Object.entries(ANALYSIS_ROUTES)) {
  const limiter = INTERACTIVE_ROUTES.has(path) ? interactiveLimiter : analyzeLimiter;
  router.post(path, protect, limiter, catchAsync(async (req, res) => {
    const body = bodyOf(req);
    // Every analysis op accepts `parameterValues` (V2-F4).
    const payload = withParameterValues(build(body), optionalParameterValues(body));
    const data = await callRunner(path, payload, { timeoutMs: ANALYZE_TIMEOUT_MS, res });
    res.json(data);
  }));
}

export default router;
