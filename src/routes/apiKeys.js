import express from 'express';
import { protect } from '../middleware/auth.js';
import { ensureUser } from '../middleware/ensureUser.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import { Encryption } from '../config/encryption.js';
import db from '../config/db.js';

const router = express.Router();

// A Gemini model id as models.list returns it, e.g. "gemini-3.5-flash-lite" (the extension picks it from a dropdown).
const MODEL_ID_RE = /^[a-z0-9][a-z0-9.\-]{0,79}$/;

function optionalModel(model) {
  if (model === undefined || model === null || model === '') return null;
  if (typeof model !== 'string' || !MODEL_ID_RE.test(model)) {
    throw new AppError('`model` must be a model id from the list, e.g. gemini-3.5-flash-lite.', 400, 'VALIDATION_ERROR');
  }
  return model;
}

/**
 * GET /api/api-keys
 * List all active, non-revoked API keys for the current user.
 */
router.get('/', protect, ensureUser, catchAsync(async (req, res) => {
  const keys = await db('api_keys')
    .where({ user_id: req.localUser.id, is_deleted: false, revoked: false })
    .select('id', 'label', 'provider', 'model', 'created_at', 'usage_count')
    .orderBy('created_at', 'desc');
  res.json(keys);
}));

/**
 * POST /api/api-keys
 * Store a new AI model API key (Encrypted, never stored raw).
 */
router.post('/', protect, ensureUser, catchAsync(async (req, res) => {
  const { provider, secret_key, label, model } = req.body;

  if (!provider || !secret_key) {
    throw new AppError('`provider` and `secret_key` are required', 400);
  }

  const modelId = optionalModel(model);
  const key_encrypted = Encryption.encrypt(secret_key);

  const [apiKey] = await db('api_keys')
    .insert({
      label: label || provider,
      provider,
      model: modelId,
      key_hash: key_encrypted,
      user_id: req.localUser.id,
      is_deleted: false,
      revoked: false,
    })
    .returning(['id', 'label', 'provider', 'model', 'created_at']);

  res.status(201).json(apiKey);
}));

/**
 * PATCH /api/api-keys/:id { model }
 * Change a saved key's model, e.g. when Google retired the stored one. Only the owner's own, active keys.
 */
router.patch('/:id', protect, ensureUser, catchAsync(async (req, res) => {
  const model = optionalModel(req.body?.model);
  if (!model) throw new AppError('`model` is required.', 400, 'VALIDATION_ERROR');
  const [apiKey] = await db('api_keys')
    .where({ id: req.params.id, user_id: req.localUser.id, is_deleted: false, revoked: false })
    .update({ model })
    .returning(['id', 'label', 'provider', 'model', 'created_at', 'usage_count']);
  if (!apiKey) throw new AppError('API key not found', 404);
  res.json(apiKey);
}));

/**
 * DELETE /api/api-keys/:id
 * Revoke and soft-delete an API key.
 */
router.delete('/:id', protect, ensureUser, catchAsync(async (req, res) => {
  const deletedCount = await db('api_keys')
    .where({ id: req.params.id, user_id: req.localUser.id, is_deleted: false })
    .update({ revoked: true, is_deleted: true });

  if (!deletedCount) {
    throw new AppError('API key not found', 404);
  }

  res.json({ message: 'API key removed successfully' });
}));

export default router;
