import { rateLimit } from 'express-rate-limit';

/**
 * Rate limits for /api/circuit (spec §12.9). Held in memory, which suits the
 * single backend instance; counters reset on restart.
 *
 * Mount after `protect` so the Keycloak user is known when the key is built.
 */

// Per user (Keycloak `sub`), falling back to the client IP.
const keyGenerator = (req) => req.kauth?.grant?.access_token?.content?.sub ?? req.ip;

function handler(req, res, _next, options) {
  // express-rate-limit sets Retry-After before calling the handler when
  // standardHeaders is on; this covers the case where it did not.
  if (!res.getHeader('Retry-After')) {
    const resetTime = req.rateLimit?.resetTime;
    const seconds = resetTime
      ? Math.max(0, Math.ceil((resetTime.getTime() - Date.now()) / 1000))
      : Math.ceil(options.windowMs / 1000);
    res.setHeader('Retry-After', String(seconds));
  }
  res.status(429).json({
    status: 'fail',
    error: 'Too many requests — try again shortly.',
    code: 'RATE_LIMITED',
  });
}

const common = {
  windowMs: 60 * 1000,
  standardHeaders: 'draft-7',
  legacyHeaders: false,
  keyGenerator,
  handler,
};

/** /extract: 300 requests per minute. */
export const extractLimiter = rateLimit({ ...common, limit: 300 });

/** /simulate, /statevector, /noise, /optimize, /sweep and /equivalence: one shared bucket of 30 per minute (run on demand). */
export const analyzeLimiter = rateLimit({ ...common, limit: 30 });

/** GET /devices (V2-F5): the list is small, static and cached; a light bucket of 60 per minute per user. */
export const devicesLimiter = rateLimit({ ...common, limit: 60 });

/**
 * /inspect and /observable (V2-F4): their own bucket of 120 per minute per user. The extension re-runs
 * them by itself, 300 ms after the last slider move (Step mode, the Observable value), so a few minutes
 * of dragging would empty the 30/min bucket the on-demand cards share. `createInteractiveLimiter` exists
 * so tests can build one with a tiny limit.
 */
export const createInteractiveLimiter = (limit = 120) => rateLimit({ ...common, limit });
export const interactiveLimiter = createInteractiveLimiter(120);

/**
 * Limiter for the unauthenticated /api/auth token routes (V2-AUTH): per client
 * IP (there is no user yet), generous because every VS Code window refreshes
 * on its own. `createAuthLimiter` exists so tests can build one with a tiny limit.
 */
export const createAuthLimiter = (limit = 30) => rateLimit({ ...common, limit });

/** POST /api/auth/refresh: 30 per minute per IP. */
export const refreshLimiter = createAuthLimiter(30);

/** /api/auth login, exchange and logout: 30 per minute per IP. */
export const authFlowLimiter = createAuthLimiter(30);
