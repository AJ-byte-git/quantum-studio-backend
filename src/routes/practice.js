import express from 'express';
import { protect, getUser } from '../middleware/auth.js';
import { ensureUser } from '../middleware/ensureUser.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import db from '../config/db.js';

const router = express.Router();

/**
 * GET /api/practice
 * Returns all attempt records for the current user, newest first.
 * Each row is a single attempt (full history model).
 */
router.get('/', protect, catchAsync(async (req, res) => {
  const user = getUser(req);
  const attempts = await db('practice_attempts')
    .where({ user_id: user.sub })
    .select('id', 'exercise_id', 'domain_id', 'passed', 'attempted_at', 'context_snapshot')
    .orderBy('attempted_at', 'desc');
  res.json(attempts);
}));

/**
 * GET /api/practice/summary
 * Returns a per-exercise summary (total attempts, pass count) for the current user.
 * Useful for the sidebar's attempt history card.
 */
router.get('/summary', protect, catchAsync(async (req, res) => {
  const user = getUser(req);
  const summary = await db('practice_attempts')
    .where({ user_id: user.sub })
    .groupBy('exercise_id', 'domain_id')
    .select(
      'exercise_id',
      'domain_id',
      db.raw('COUNT(*) AS total_attempts'),
      db.raw('SUM(CASE WHEN passed THEN 1 ELSE 0 END) AS pass_count'),
      db.raw('MAX(attempted_at) AS last_attempted_at')
    )
    .orderBy('last_attempted_at', 'desc');
  res.json(summary);
}));

/**
 * POST /api/practice
 * Records a single exercise attempt as a new row (full history).
 * Body: { exercise_id, domain_id, passed, context_snapshot? }
 *
 * Side effects:
 *  - Upserts user_struggle_log (increment attempts; +failures if !passed)
 *  - Upserts user_daily_activity (increment exercises_completed if passed)
 */
router.post('/', protect, ensureUser, catchAsync(async (req, res) => {
  const user = getUser(req);
  const { exercise_id, domain_id, passed, context_snapshot } = req.body;

  if (!exercise_id || !domain_id || passed === undefined) {
    throw new AppError('`exercise_id`, `domain_id`, and `passed` are required', 400);
  }

  // ── 1. Always INSERT a new attempt row ──────────────────────────────────
  const [attempt] = await db('practice_attempts')
    .insert({
      user_id: user.sub,
      exercise_id,
      domain_id,
      passed,
      context_snapshot: context_snapshot ?? null,
      // attempted_at defaults to NOW() via DB default
    })
    .returning(['id', 'exercise_id', 'domain_id', 'passed', 'attempted_at']);

  // ── 2. Upsert struggle log (concept_id = exercise_id) ────────────────────
  await db('user_struggle_log')
    .insert({
      user_id: user.sub,
      concept_id: exercise_id,
      attempts: 1,
      failures: passed ? 0 : 1,
      last_attempted_at: db.fn.now(),
    })
    .onConflict(['user_id', 'concept_id'])
    .merge({
      attempts: db.raw('user_struggle_log.attempts + 1'),
      failures: passed
        ? db.raw('user_struggle_log.failures')
        : db.raw('user_struggle_log.failures + 1'),
      last_attempted_at: db.fn.now(),
    });

  // ── 3. Update daily activity (only on pass) ───────────────────────────────
  if (passed) {
    const today = new Date().toISOString().slice(0, 10); // YYYY-MM-DD
    await db('user_daily_activity')
      .insert({
        user_id: user.sub,
        activity_date: today,
        exercises_completed: 1,
      })
      .onConflict(['user_id', 'activity_date'])
      .merge({
        exercises_completed: db.raw('user_daily_activity.exercises_completed + 1'),
      });
  }

  res.status(201).json(attempt);
}));

export default router;
