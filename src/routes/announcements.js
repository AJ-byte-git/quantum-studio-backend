import express from 'express';
import db from '../config/db.js';

const router = express.Router();

/**
 * GET /api/announcements
 * Fetch all active (non-deleted, non-expired) announcements. Publicly accessible.
 * DB cols: title, content, target_role, is_deleted, expires_at
 */
router.get('/', async (req, res) => {
  try {
    const now = new Date();
    const announcements = await db('announcements')
      .where({ is_deleted: false })
      .where(function () {
        this.whereNull('expires_at').orWhere('expires_at', '>', now);
      })
      .select('id', 'title', 'content', 'target_role', 'created_at', 'expires_at')
      .orderBy('created_at', 'desc');
    res.json(announcements);
  } catch (err) {
    console.error('[GET /api/announcements]', err);
    res.status(500).json({ error: 'Failed to fetch announcements' });
  }
});

export default router;
