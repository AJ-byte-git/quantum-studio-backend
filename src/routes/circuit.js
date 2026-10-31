import express from 'express';
import { protect } from '../middleware/auth.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';

const router = express.Router();
const QISKIT_RUNNER_URL = process.env.QISKIT_RUNNER_URL || 'http://localhost:5001';

/**
 * POST /api/circuit/extract
 * Proxies code extraction to the qiskit-runner microservice in Docker.
 * Body: { code: string }
 */
router.post('/extract', protect, catchAsync(async (req, res) => {
  const { code } = req.body || {};

  if (typeof code !== 'string' || code.trim().length === 0) {
    throw new AppError('`code` is required and must be a non-empty string', 400);
  }

  // Cap size at 100 KB to match the container's limits
  if (code.length > 100_000) {
    throw new AppError('Code too large (>100 KB). Reduce the file size.', 413);
  }

  const url = `${QISKIT_RUNNER_URL}/extract`;
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), 8000); // slightly higher than container's 5s timeout

  let resp;
  try {
    resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ code }),
      signal: controller.signal,
    });
  } catch (err) {
    clearTimeout(timeoutId);
    if (err.name === 'AbortError') {
      throw new AppError('Circuit extraction timed out (qiskit-runner was slow)', 504);
    }
    console.error('[circuit/extract] network error calling qiskit-runner:', err);
    throw new AppError('Failed to connect to qiskit-runner service', 502);
  }
  clearTimeout(timeoutId);

  const data = await resp.json().catch(() => null);

  if (!resp.ok) {
    const status = resp.status;
    const msg = data?.error || 'Unknown error from qiskit-runner';
    console.error(`[circuit/extract] qiskit-runner returned ${status}:`, msg);
    throw new AppError(msg, status >= 400 && status < 500 ? status : 502);
  }

  res.json(data);
}));

export default router;
