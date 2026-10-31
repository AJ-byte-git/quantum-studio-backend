import express from 'express';
import { protect, getUser } from '../middleware/auth.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import db from '../config/db.js';

const router = express.Router();

/**
 * GET /api/progress/struggle
 * Returns struggle metrics for all concepts attempted by the current user.
 */
router.get('/struggle', protect, catchAsync(async (req, res) => {
  const user = getUser(req);
  const logs = await db('user_struggle_log')
    .where({ user_id: user.sub })
    .select('concept_id', 'attempts', 'failures', 'last_attempted_at')
    .orderBy('failures', 'desc');

  // Compute struggle score for each
  const result = logs.map(log => ({
    ...log,
    score: log.attempts > 0 ? (log.failures / log.attempts) : 0
  }));

  res.json(result);
}));

/**
 * POST /api/progress/adaptive-path
 * Takes a list of concept IDs and returns them reordered based on struggle score.
 * Body: { conceptIds: string[] }
 */
router.post('/adaptive-path', protect, catchAsync(async (req, res) => {
  const user = getUser(req);
  const { conceptIds } = req.body;

  if (!conceptIds || !Array.isArray(conceptIds)) {
    throw new AppError('`conceptIds` array is required in body', 400);
  }

  const logs = await db('user_struggle_log')
    .where({ user_id: user.sub })
    .whereIn('concept_id', conceptIds);

  const logMap = new Map();
  logs.forEach(log => {
    logMap.set(log.concept_id, log.attempts > 0 ? (log.failures / log.attempts) : 0);
  });

  // Sort: higher struggle score first. If equal score (or no data), maintain original order? 
  // Actually, we want weak areas first.
  const reordered = [...conceptIds].sort((a, b) => {
    const scoreA = logMap.get(a) || 0;
    const scoreB = logMap.get(b) || 0;
    return scoreB - scoreA; // Descending
  });

  res.json(reordered);
}));

/**
 * GET /api/progress/learn
 * Returns all completed lesson IDs for the current user in a given domain.
 * Query: ?domain_id=quantum
 */
router.get('/learn', protect, catchAsync(async (req, res) => {
  const user = getUser(req);
  const { domain_id } = req.query;

  if (!domain_id) {
    throw new AppError('`domain_id` query parameter is required', 400);
  }

  const rows = await db('progress_learn')
    .where({ user_id: user.sub, domain_id })
    .select('lesson_id');

  res.json(rows.map(r => r.lesson_id));
}));

/**
 * POST /api/progress/learn
 * Records a lesson as completed for the current user.
 * Body: { lesson_id: string, domain_id: string }
 */
router.post('/learn', protect, catchAsync(async (req, res) => {
  const user = getUser(req);
  const { lesson_id, domain_id } = req.body;

  if (!lesson_id || !domain_id) {
    throw new AppError('`lesson_id` and `domain_id` are required in body', 400);
  }

  await db('progress_learn')
    .insert({
      user_id: user.sub,
      lesson_id,
      domain_id,
      completed_at: db.fn.now(),
      created_at: db.fn.now(),
    })
    .onConflict(['user_id', 'lesson_id', 'domain_id'])
    .ignore(); // idempotent — completing an already-completed lesson is a no-op

  res.status(201).json({ lesson_id, domain_id, completed: true });
}));

export default router;
