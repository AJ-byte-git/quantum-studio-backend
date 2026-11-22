import { AppError } from '../middleware/errorHandler.js';
import { Encryption } from '../config/encryption.js';

/**
 * The user's saved Gemini keys (`api_keys`), for Ask, Agent and the model list. The decrypted secret is returned
 * to the caller only, never logged. `createKeyStore(db)` takes the knex instance so tests can pass a fake store
 * with the same three methods instead.
 */
export const GEMINI_PROVIDER = 'Google Gemini';

export const noKeyError = () => new AppError('No Gemini API key configured. Add one in Settings.', 400, 'NO_API_KEY');

export function createKeyStore(db) {
  async function listKeys(userId) {
    return db('api_keys')
      .where({ user_id: userId, provider: GEMINI_PROVIDER, is_deleted: false, revoked: false })
      .select('id', 'label', 'key_hash', 'model', 'usage_count')
      .orderBy('created_at', 'desc');
  }

  return {
    listKeys,

    /** Decrypts one row: `{ id, label, model, secret }`. Throws a plain Error on a broken row. */
    decrypt(row) {
      return { id: row.id, label: row.label, model: row.model || null, secret: Encryption.decrypt(row.key_hash) };
    },

    /** The key with `apiKeyId` (else the most recent one), decrypted. 400 NO_API_KEY when the user has none. */
    async pickKey(userId, apiKeyId) {
      const rows = await listKeys(userId);
      if (!rows || rows.length === 0) throw noKeyError();
      const row = (apiKeyId !== undefined && apiKeyId !== null && apiKeyId !== ''
        ? rows.find(k => String(k.id) === String(apiKeyId))
        : undefined) || rows[0];
      try {
        return { id: row.id, label: row.label, model: row.model || null, secret: Encryption.decrypt(row.key_hash) };
      } catch {
        console.error(`[ai] Could not decrypt API key id ${row.id} (was ENCRYPTION_KEY changed?)`);
        throw new AppError('This API key could not be read on the server. Remove it and add it again in Settings.', 500, 'KEY_UNREADABLE');
      }
    },

    async incrementUsage(id, n = 1) {
      await db('api_keys').where({ id }).increment('usage_count', n);
    },
  };
}
