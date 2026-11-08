import express from 'express';
import { protect, getUser } from '../middleware/auth.js';
import { ensureUser } from '../middleware/ensureUser.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import { Encryption } from '../config/encryption.js';
import db from '../config/db.js';

const router = express.Router();

const DEFAULT_GEMINI_MODEL = 'gemini-2.0-flash';
const GEMINI_TIMEOUT_MS = 30_000;

/**
 * Calls Gemini with a given secret key and model.
 * Returns { ok: boolean, status: number, data: any }
 */
async function callGemini(secret, model, fullPrompt) {
  const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(model)}:generateContent?key=${encodeURIComponent(secret)}`;
  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), GEMINI_TIMEOUT_MS);

  let resp;
  try {
    resp = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        contents: [{ role: 'user', parts: [{ text: fullPrompt }] }],
      }),
      signal: controller.signal,
    });
  } catch (err) {
    clearTimeout(timeoutId);
    if (err.name === 'AbortError') return { ok: false, status: 504, data: null };
    return { ok: false, status: 502, data: null };
  }
  clearTimeout(timeoutId);

  if (!resp.ok) {
    let errorBody = null;
    try { errorBody = await resp.json(); } catch { /* ignore */ }
    return { ok: false, status: resp.status, data: errorBody };
  }

  const data = await resp.json().catch(() => null);
  return { ok: true, status: resp.status, data };
}

/**
 * POST /api/ai/chat
 * Proxies a chat request to Google Gemini using the user's stored encrypted key.
 * Supports optional apiKeyId for multi-key selection.
 * Auto-switches to another key on 429 Rate Limit errors.
 *
 * Body: { message: string, code?: string, isSocratic?: boolean, apiKeyId?: string }
 * Response: { reply: string, switchedToKey?: string }
 */
router.post('/chat', protect, ensureUser, catchAsync(async (req, res) => {
  const { message, code, isSocratic, apiKeyId } = req.body || {};

  if (typeof message !== 'string' || message.trim().length === 0) {
    throw new AppError('`message` is required and must be a non-empty string', 400);
  }

  // 1. Fetch all active Gemini keys for this user
  const allKeys = await db('api_keys')
    .where({
      user_id: req.localUser.id,
      provider: 'Google Gemini',
      is_deleted: false,
      revoked: false,
    })
    .select('id', 'label', 'key_hash', 'model', 'usage_count')
    .orderBy('created_at', 'desc');

  if (!allKeys || allKeys.length === 0) {
    throw new AppError('No Gemini API key configured. Add one in Settings.', 400);
  }

  // 2. Pick the requested key (by apiKeyId) or default to most recent
  let primaryKey = apiKeyId
    ? allKeys.find(k => String(k.id) === String(apiKeyId))
    : allKeys[0];

  if (!primaryKey) {
    primaryKey = allKeys[0]; // fallback if provided ID not found
  }

  // Keys to try: primary first, then the rest for auto-switching
  const keyQueue = [primaryKey, ...allKeys.filter(k => k.id !== primaryKey.id)];

  // 3. Pull struggle metrics for this user.
  // user_struggle_log is keyed by the Keycloak sub (see practice.js), not by users.id.
  const struggleRows = await db('user_struggle_log')
    .where({ user_id: getUser(req).sub })
    .select('concept_id', 'attempts', 'failures')
    .orderBy('failures', 'desc');

  const struggleLines = struggleRows.length === 0
    ? '- (none yet)'
    : struggleRows.map(r => {
        const pct = r.attempts > 0 ? Math.round((r.failures / r.attempts) * 100) : 0;
        return `- ${r.concept_id}: ${pct}%`;
      }).join('\n');

  // 4. Build the prompt server-side
  const codeBlock = (typeof code === 'string' && code.length > 0) ? code.slice(0, 8000) : 'No active file.';
  const socraticSuffix = isSocratic
    ? '\n[SOCRATIC MODE ACTIVE] Do not give direct answers. Ask guiding questions only.'
    : '';

  const fullPrompt =
    `[CONTEXT]\n` +
    `Current Code:\n${codeBlock}\n\n` +
    `User's Struggle History (failure rates per concept):\n${struggleLines}\n` +
    `[/CONTEXT]${socraticSuffix}\n\n` +
    `User Question: ${message}`;

  // 5. Try keys in order, auto-switching on 429
  let usedKey = null;
  let geminiResult = null;
  let switchedToKeyLabel = null;

  for (let i = 0; i < keyQueue.length; i++) {
    const keyRow = keyQueue[i];
    let secret;
    try {
      secret = Encryption.decrypt(keyRow.key_hash);
    } catch (err) {
      console.error('[ai/chat] Decrypt failure for key', keyRow.id, err);
      continue; // skip this key and try the next
    }

    const model = keyRow.model || DEFAULT_GEMINI_MODEL;
    console.log(`[ai/chat] Trying key "${keyRow.label}" (id: ${keyRow.id})`);

    geminiResult = await callGemini(secret, model, fullPrompt);

    if (geminiResult.ok) {
      usedKey = keyRow;
      if (i > 0) switchedToKeyLabel = keyRow.label; // we switched
      break;
    }

    if (geminiResult.status === 429) {
      console.warn(`[ai/chat] Key "${keyRow.label}" hit rate limit (429). ${i + 1 < keyQueue.length ? 'Switching to next key...' : 'No more keys to try.'}`);
      continue; // try next key
    }

    // Non-429 error — don't retry
    break;
  }

  // 6. Handle final result
  if (!geminiResult || !geminiResult.ok) {
    const status = geminiResult?.status || 502;
    const geminiMsg = geminiResult?.data?.error?.message;

    if (status === 429 && keyQueue.length > 1) {
      throw new AppError(`All ${keyQueue.length} API keys have exceeded their rate limits (429). Please add a new key or wait before retrying.`, 429);
    }
    if (status === 429) {
      throw new AppError(`Rate limit exceeded (429): Your API key has hit its quota. Add another key in Settings for automatic failover.`, 429);
    }
    if (status === 504) throw new AppError('Gemini request timed out (504). Your prompt may be too long.', 504);
    if (status === 502) throw new AppError('Failed to reach Gemini API (502). Check your internet connection.', 502);

    console.error(`[ai/chat] Gemini ${status}:`, JSON.stringify(geminiResult?.data || '').slice(0, 300));
    throw new AppError(`Gemini API error (${status})${geminiMsg ? ': ' + geminiMsg.slice(0, 200) : ''}`, 502);
  }

  // 7. Increment usage count for the used key
  await db('api_keys').where({ id: usedKey.id }).increment('usage_count', 1).catch(() => {});

  // 8. Extract reply
  const reply = geminiResult.data?.candidates?.[0]?.content?.parts?.[0]?.text;
  if (!reply || typeof reply !== 'string') {
    console.error('[ai/chat] Unexpected Gemini response shape:', JSON.stringify(geminiResult.data).slice(0, 500));
    throw new AppError('Unexpected Gemini response shape', 502);
  }

  const responsePayload = { reply };
  if (switchedToKeyLabel) {
    responsePayload.switchedToKey = switchedToKeyLabel;
    console.log(`[ai/chat] Auto-switched to key: "${switchedToKeyLabel}"`);
  }

  res.json(responsePayload);
}));

export default router;
