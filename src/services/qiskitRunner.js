import { AppError } from '../middleware/errorHandler.js';

const QISKIT_RUNNER_URL = process.env.QISKIT_RUNNER_URL || 'http://localhost:5001';

/**
 * POST `payload` (or, with `method: 'GET'`, just GET `path`) to the qiskit-runner and return its parsed JSON.
 *
 * The call is aborted when `timeoutMs` passes or when the client disconnects
 * (`res` closes before a response was written), so abandoned requests do not
 * hold a backend connection.
 *
 * Errors (all AppError):
 *   504 RUNNER_TIMEOUT      runner did not answer within timeoutMs
 *   499 CLIENT_CLOSED       client disconnected; the error handler sends nothing
 *   502 RUNNER_UNAVAILABLE  runner unreachable (ECONNREFUSED, DNS, …)
 *   4xx (runner's status)   runner rejected the request; its `error`, `code` and (for runtime
 *                           errors in the user's code) `line`, `rule` for a compose/append width mistake,
 *                           and `parameters` for UNBOUND_PARAMETERS (V2-F1), pass through
 *   503 RUNNER_BUSY         every runner job slot stayed busy (transient); the runner's
 *                           Retry-After header passes through
 *   502 INTERNAL_ERROR      runner answered any other 5xx (its message passes through, and
 *                           its code if it sent one) or returned a body that is not valid JSON
 *
 * `signal` (V2-F7 agent runs) aborts the call too, e.g. when the run is cancelled; that rejects with
 * 499 CLIENT_CLOSED like a client disconnect.
 *
 * @param {string} path   runner path, e.g. '/extract'
 * @param {object} payload JSON body
 * @param {{ timeoutMs: number, res?: import('express').Response, method?: 'POST' | 'GET', signal?: AbortSignal }} options
 */
export async function callRunner(path, payload, { timeoutMs, res, method = 'POST', signal }) {
  const controller = new AbortController();
  let abortReason = null;

  const onSignal = () => {
    abortReason ??= 'client';
    controller.abort();
  };
  if (signal?.aborted) onSignal(); else signal?.addEventListener('abort', onSignal, { once: true });

  const timer = setTimeout(() => {
    abortReason ??= 'timeout';
    controller.abort();
  }, timeoutMs);

  const onClose = () => {
    if (!res.writableFinished) {
      abortReason ??= 'client';
      controller.abort();
    }
  };
  res?.on('close', onClose);

  const abortError = () =>
    abortReason === 'client'
      ? new AppError('Client closed request', 499, 'CLIENT_CLOSED')
      : new AppError('qiskit-runner did not respond in time', 504, 'RUNNER_TIMEOUT');

  try {
    let resp;
    try {
      resp = await fetch(`${QISKIT_RUNNER_URL}${path}`, method === 'GET'
        ? { method, signal: controller.signal }
        : {
          method,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
          signal: controller.signal,
        });
    } catch (err) {
      if (abortReason) throw abortError();
      console.error(`[qiskitRunner] ${path}: cannot reach qiskit-runner:`, err.cause?.code || err.message);
      throw new AppError(
        'qiskit-runner is not running. Start it with: docker compose --profile qiskit up -d qiskit-runner',
        502,
        'RUNNER_UNAVAILABLE',
      );
    }

    // Reading the body can be aborted too, so re-check afterwards.
    const data = await resp.json().catch(() => null);
    if (abortReason) throw abortError();

    if (!resp.ok) {
      const message = data?.error || `qiskit-runner returned HTTP ${resp.status}`;
      if (resp.status >= 400 && resp.status < 500) {
        // `line` (V2-F3) is the source line of a runtime error in the user's code;
        // `parameters` (V2-F1) the unbound parameter names of UNBOUND_PARAMETERS.
        throw new AppError(message, resp.status, data?.code, undefined, data?.line, data?.rule, data?.parameters);
      }
      if (resp.status === 503 && data?.code === 'RUNNER_BUSY') {
        const retryAfter = resp.headers.get('retry-after') || '1';
        throw new AppError(message, 503, 'RUNNER_BUSY', { 'Retry-After': retryAfter });
      }
      throw new AppError(message, 502, data?.code ?? 'INTERNAL_ERROR');
    }

    if (data === null) {
      throw new AppError('qiskit-runner returned an invalid response', 502, 'INTERNAL_ERROR');
    }
    return data;
  } finally {
    clearTimeout(timer);
    res?.off('close', onClose);
    signal?.removeEventListener('abort', onSignal);
  }
}
