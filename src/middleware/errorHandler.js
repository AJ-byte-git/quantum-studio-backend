/**
 * Custom Error Class for application-level errors.
 *
 * `code` is an optional machine-readable error code (e.g. 'CIRCUIT_NOT_FOUND',
 * spec §12.2). `headers` are optional response headers the error handler sets
 * (e.g. `{ 'Retry-After': '1' }`). `line` is the optional 1-based source line
 * of a user-code runtime error and `rule` the diagnostics rule id the runner
 * gave it, e.g. 'compose-width' (both V2-F3). `parameters` is the list of
 * unbound parameter names of an UNBOUND_PARAMETERS error (V2-F1). Existing
 * `new AppError(msg, status)` calls are unaffected.
 */
export class AppError extends Error {
  constructor(message, status = 500, code = undefined, headers = undefined, line = undefined, rule = undefined,
    parameters = undefined) {
    super(message);
    this.status = status;
    this.code = code;
    this.headers = headers;
    this.line = line;
    this.rule = rule;
    this.parameters = parameters;
    this.isOperational = true;
    Error.captureStackTrace(this, this.constructor);
  }
}

/** Unbound parameter names passed through on UNBOUND_PARAMETERS (the runner sends at most this many). */
const MAX_PARAMETER_NAMES = 1000;

/**
 * Machine-readable code for an error, or undefined.
 * Only AppErrors and body-parser errors get one: Node system errors also carry
 * a `code` ('ECONNREFUSED', …) that must not leak into the response.
 */
function errorCode(err) {
  if (err instanceof AppError) return err.code;
  if (err.type === 'entity.too.large') return 'PAYLOAD_TOO_LARGE';
  if (err.type === 'entity.parse.failed') return 'VALIDATION_ERROR';
  return undefined;
}

/**
 * Global Error Handling Middleware
 * Body: { status: 'fail' | 'error', error: string, code?: string, line?: number, rule?: string,
 *         parameters?: string[] }
 */
export const errorHandler = (err, req, res, next) => {
  const status = err.status || 500;
  const message = err.message || 'Internal server error';
  const code = errorCode(err);

  // The client went away: there is nobody to answer and nothing worth logging.
  if (code === 'CLIENT_CLOSED') return;

  // Log the error for the developer
  // Path only: query strings can carry one-time sign-in codes and state (/api/auth/callback).
  console.error(`[Error] ${req.method} ${req.originalUrl.split('?')[0]} — ${message}${code ? ` (${code})` : ''}`);
  if (status === 500) {
    console.error(err.stack);
  }

  if (res.headersSent) return next(err);

  if (err instanceof AppError && err.headers) res.set(err.headers);

  const body = {
    status: status >= 500 ? 'error' : 'fail',
    error: message,
  };
  if (code) body.code = code;
  if (err instanceof AppError && Number.isInteger(err.line) && err.line > 0) body.line = err.line;
  if (err instanceof AppError && typeof err.rule === 'string' && /^[a-z][a-z0-9-]{0,63}$/.test(err.rule)) body.rule = err.rule;
  if (err instanceof AppError && Array.isArray(err.parameters) && err.parameters.every(p => typeof p === 'string')) {
    body.parameters = err.parameters.slice(0, MAX_PARAMETER_NAMES);
  }

  res.status(status).json(body);
};

/**
 * Wrapper for async routes to catch errors and pass them to the error handler.
 */
export const catchAsync = (fn) => {
  return (req, res, next) => {
    fn(req, res, next).catch(next);
  };
};
