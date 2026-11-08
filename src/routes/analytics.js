import express from 'express';
import { keycloak } from '../config/keycloak.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import userService from '../services/UserService.js';
import db from '../config/db.js';

const router = express.Router();

/**
 * POST /api/analytics
 * Log a client-side analytics event.
 * Accepts optional auth — anonymous events stored with null user_id.
 * DB cols: user_id (varchar, nullable; holds the stringified users.id, no FK), event_type,
 * event_metadata (jsonb)
 */
router.post('/', keycloak.checkSso(), catchAsync(async (req, res) => {
  const { event_type, event_metadata } = req.body;

  if (!event_type) {
    throw new AppError('`event_type` is required', 400);
  }

  // Resolve internal users.id when authenticated; null otherwise.
  const grant = req.kauth?.grant;
  let userId = null;
  if (grant?.access_token?.content) {
    const localUser = await userService.upsertUser(grant.access_token.content);
    userId = localUser?.id ?? null;
  }

  const [event] = await db('analytics_events')
    .insert({
      user_id: userId,
      event_type,
      event_metadata: event_metadata ? JSON.stringify(event_metadata) : null,
    })
    .returning(['id', 'event_type', 'created_at']);

  res.status(201).json(event);
}));

export default router;
