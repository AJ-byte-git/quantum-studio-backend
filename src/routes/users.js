import express from 'express';
import { protect, getUser } from '../middleware/auth.js';
import db from '../config/db.js';

const router = express.Router();

/**
 * GET /api/users/me
 * Get current user profile.
 */
router.get('/me', protect, async (req, res) => {
  try {
    const user = getUser(req);
    const dbUser = await db('users')
      .where({ keycloak_id: user.sub, is_deleted: false })
      .first();
    
    if (!dbUser) {
      return res.status(404).json({ error: 'User not found' });
    }
    res.json(dbUser);
  } catch (err) {
    console.error('[GET /api/users/me]', err);
    res.status(500).json({ error: 'Failed to fetch user' });
  }
});

/**
 * POST /api/users
 * Manually add a user (primarily for administrative or sync purposes).
 */
router.post('/', protect, async (req, res) => {
  try {
    const { keycloak_id, email, display_name } = req.body;

    if (!keycloak_id || !email) {
      return res.status(400).json({ error: 'keycloak_id and email are required' });
    }

    const [user] = await db('users')
      .insert({
        keycloak_id,
        email,
        // users.display_name is NOT NULL
        display_name: display_name || email || 'User',
        is_deleted: false
      })
      .onConflict('keycloak_id')
      .merge()
      .returning('*');

    res.status(201).json(user);
  } catch (err) {
    console.error('[POST /api/users]', err);
    res.status(500).json({ error: 'Failed to create user' });
  }
});

/**
 * DELETE /api/users/:id
 * Soft delete a user account.
 */
router.delete('/:id', protect, async (req, res) => {
  try {
    // Only allow users to delete themselves or admins
    const currentUser = getUser(req);
    const targetUserId = req.params.id;

    // The param is either the internal integer ID or the Keycloak ID (a UUID string).
    // Only compare it to users.id when it is a plain, in-range integer; otherwise Postgres
    // rejects the query ("invalid input syntax for type integer") and the request 500s.
    const isInternalId = /^\d{1,9}$/.test(targetUserId);
    const user = await db('users')
      .where(function() {
        if (isInternalId) {
          this.where('id', Number(targetUserId)).orWhere('keycloak_id', targetUserId);
        } else {
          this.where('keycloak_id', targetUserId);
        }
      })
      .andWhere({ is_deleted: false })
      .first();

    if (!user) {
      return res.status(404).json({ error: 'User not found' });
    }

    if (user.keycloak_id !== currentUser.sub && !currentUser.roles.includes('admin')) {
      return res.status(403).json({ error: 'Permission denied' });
    }

    await db('users')
      .where({ id: user.id })
      .update({ is_deleted: true, updated_at: db.fn.now() });

    res.json({ message: 'User deleted successfully' });
  } catch (err) {
    console.error('[DELETE /api/users/:id]', err);
    res.status(500).json({ error: 'Failed to delete user' });
  }
});

export default router;
