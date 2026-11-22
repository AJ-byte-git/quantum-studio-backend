import express from 'express';
import { protect } from '../middleware/auth.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import userService from '../services/UserService.js';
import db from '../config/db.js';

const router = express.Router();

/**
 * POST /api/analytics
 * Log a client-side analytics event. **Authenticated only** (V2 spec T3): a request without a valid Bearer token
 * is rejected by `protect` (keycloak-connect, bearer-only: 403) before this handler runs, so there are no
 * anonymous events and `user_id` is always set.
 *
 * (Until V2-T this route used `keycloak.checkSso()`, documented as "optional auth". In bearer-only mode that
 * rejected plain unauthenticated requests too, but its `?error=login_required` branch let a second request with
 * the same session cookie through with no user. `protect` has no such path.)
 *
 * DB cols: user_id (varchar, nullable in the schema; holds the stringified users.id, no FK), event_type,
 * event_metadata (jsonb)
 */
router.post('/', protect, catchAsync(async (req, res) => {
  const { event_type, event_metadata } = req.body || {};

  if (!event_type) {
    throw new AppError('`event_type` is required', 400);
  }

  const localUser = await userService.upsertUser(req.kauth.grant.access_token.content);
  if (!localUser?.id) throw new AppError('Could not resolve the signed-in user.', 500);

  const [event] = await db('analytics_events')
    .insert({
      user_id: localUser.id,
      event_type,
      event_metadata: event_metadata ? JSON.stringify(event_metadata) : null,
    })
    .returning(['id', 'event_type', 'created_at']);

  res.status(201).json(event);
}));

export default router;
