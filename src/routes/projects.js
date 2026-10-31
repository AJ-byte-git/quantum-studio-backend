import express from 'express';
import { protect } from '../middleware/auth.js';
import { ensureUser } from '../middleware/ensureUser.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import db from '../config/db.js';

const router = express.Router();

/**
 * GET /api/projects
 * List all active projects for the authenticated user.
 */
router.get('/', protect, ensureUser, catchAsync(async (req, res) => {
  const projects = await db('projects')
    .where({ owner_id: req.localUser.id, is_deleted: false })
    .select('id', 'name', 'description', 'path', 'updated_at')
    .orderBy('updated_at', 'desc');
  res.json(projects);
}));

/**
 * POST /api/projects/sync
 * Called by the VS Code extension when a workspace folder is opened.
 * Upserts by (owner_id, path) — creates if new, updates name + timestamp if known.
 */
router.post('/sync', protect, ensureUser, catchAsync(async (req, res) => {
  const { name, path } = req.body;

  if (!name) {
    throw new AppError('`name` is required', 400);
  }

  const existing = path
    ? await db('projects').where({ owner_id: req.localUser.id, path, is_deleted: false }).first()
    : null;

  let project;
  if (existing) {
    [project] = await db('projects')
      .where({ id: existing.id })
      .update({ name, updated_at: db.fn.now() })
      .returning('*');
  } else {
    [project] = await db('projects')
      .insert({ name, path: path || null, owner_id: req.localUser.id, is_deleted: false })
      .returning('*');
  }

  res.status(200).json(project);
}));

/**
 * DELETE /api/projects/:id
 * Soft delete a project.
 */
router.delete('/:id', protect, ensureUser, catchAsync(async (req, res) => {
  const deletedCount = await db('projects')
    .where({ id: req.params.id, owner_id: req.localUser.id, is_deleted: false })
    .update({ is_deleted: true, updated_at: db.fn.now() });

  if (!deletedCount) {
    throw new AppError('Project not found', 404);
  }

  res.json({ message: 'Project removed successfully' });
}));

export default router;
