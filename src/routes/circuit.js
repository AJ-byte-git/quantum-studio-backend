import express from 'express';
import { protect } from '../middleware/auth.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import { extractLimiter, analyzeLimiter } from '../middleware/rateLimit.js';
import { callRunner } from '../services/qiskitRunner.js';

/**
 * Circuit endpoints (spec §12). Every route: protect → rate limiter → handler.
 * The handler validates the body, then proxies to the qiskit-runner. The
 * runner validates again (defence in depth).
 */
const router = express.Router();

const MAX_CODE_CHARS = 100_000;
const MAX_SHOTS = 100_000;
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

function requireCircuitName(body) {
  const { circuit } = body;
  if (typeof circuit !== 'string' || !CIRCUIT_NAME_RE.test(circuit)) {
    throw invalid('`circuit` is required and must be a Python variable name.');
  }
  return circuit;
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
 * Analysis routes — spec §12.4–§12.7. Each `build` validates the body and
 * returns the runner payload with defaults applied.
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
};

for (const [path, build] of Object.entries(ANALYSIS_ROUTES)) {
  router.post(path, protect, analyzeLimiter, catchAsync(async (req, res) => {
    const payload = build(bodyOf(req));
    const data = await callRunner(path, payload, { timeoutMs: ANALYZE_TIMEOUT_MS, res });
    res.json(data);
  }));
}

export default router;
