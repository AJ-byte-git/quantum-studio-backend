import express from 'express';
import path from 'node:path';
import { protect as keycloakProtect, getUser } from '../middleware/auth.js';
import { ensureUser as realEnsureUser } from '../middleware/ensureUser.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import { agentStartLimiter, agentPollLimiter, modelsLimiter, accountRunnerCall } from '../middleware/rateLimit.js';
import db from '../config/db.js';
import { callRunner } from '../services/qiskitRunner.js';
import {
  geminiClient, modelCatalog, pacer as defaultPacer, geminiFailure, redact, defaultModelFrom, RATE_LIMIT_MESSAGE,
} from '../services/gemini.js';
import { createKeyStore, noKeyError } from '../services/geminiKeys.js';
import { createAgentService, AGENT_CAPS } from '../services/agent/agentService.js';
import { runtimeConfig } from '../config/runtime.js';

/**
 * /api/ai: Ask (`POST /chat`), the model list for Settings (`/models`) and Agent mode (`/agent`, V2-F7).
 *
 * `createAiRouter(deps)` builds the router from its dependencies so the tests can use a fake Gemini, a fake key
 * store and a fake runner; the default export uses the real ones.
 */

const MAX_CODE_CHARS = 100_000;        // the /api/circuit code limit (spec §12.1)
const MAX_GOAL_CHARS = 2_000;
const MAX_FILE_NAME_CHARS = 255;
const MAX_KEY_CHARS = 512;
const CIRCUIT_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;

const invalid = (message) => new AppError(message, 400, 'VALIDATION_ERROR');
const codePoints = (s) => (s.length > 1000 ? [...s].length : s.length);

function requireLocalUser(req) {
  if (!req.localUser?.id) throw new AppError('Your user record could not be loaded. Try again shortly.', 503, 'USER_UNAVAILABLE');
  return { id: req.localUser.id, sub: getUser(req)?.sub ?? String(req.localUser.id) };
}

/** POST /agent body → the run input, or 400/413. */
function agentInput(body) {
  if (body === null || typeof body !== 'object' || Array.isArray(body)) throw invalid('Request body must be a JSON object.');
  const { goal, fileText, fileName, documentVersion, apiKeyId, selectedCircuit } = body;
  if (typeof goal !== 'string' || goal.trim().length === 0) throw invalid('`goal` is required: describe what the file should do.');
  if (codePoints(goal) > MAX_GOAL_CHARS) throw invalid(`\`goal\` is too long (the limit is ${MAX_GOAL_CHARS.toLocaleString('en-US')} characters).`);
  if (typeof fileText !== 'string' || fileText.length === 0) throw invalid('`fileText` is required and must be a non-empty string.');
  if (fileText.length > MAX_CODE_CHARS && [...fileText].length > MAX_CODE_CHARS) {
    throw new AppError(`Code too large (over ${MAX_CODE_CHARS.toLocaleString('en-US')} characters). Reduce the file size.`, 413, 'PAYLOAD_TOO_LARGE');
  }
  if (typeof fileName !== 'string' || fileName.trim().length === 0 || fileName.length > MAX_FILE_NAME_CHARS) {
    throw invalid('`fileName` is required (the file\'s name, at most 255 characters).');
  }
  if (!Number.isSafeInteger(documentVersion) || documentVersion < 0) throw invalid('`documentVersion` must be a non-negative integer.');
  if (apiKeyId !== undefined && apiKeyId !== null && !['string', 'number'].includes(typeof apiKeyId)) throw invalid('`apiKeyId` must be a key id.');
  if (selectedCircuit !== undefined && selectedCircuit !== null && (typeof selectedCircuit !== 'string' || !CIRCUIT_NAME_RE.test(selectedCircuit))) {
    throw invalid('`selectedCircuit` must be a Python variable name.');
  }
  // Only the base name, without control characters: it is shown to the model and in the UI.
  const cleanName = path.basename(fileName.replace(/\\/g, '/')).replace(/[\u0000-\u001f\u007f]/g, '').slice(0, 120) || 'file.py';
  return {
    goal: goal.trim(),
    fileText,
    fileName: cleanName,
    documentVersion,
    apiKeyId: apiKeyId ?? undefined,
    selectedCircuit: selectedCircuit || undefined,
  };
}

export function createAiRouter({
  gemini = geminiClient,
  catalog = modelCatalog,
  pacer = defaultPacer,
  keyStore = createKeyStore(db),
  struggleRows = (sub) => db('user_struggle_log').where({ user_id: sub }).select('concept_id', 'attempts', 'failures').orderBy('failures', 'desc'),
  runner = callRunner,
  account = accountRunnerCall,
  auth = [keycloakProtect, realEnsureUser],
  limiters = { agentStart: agentStartLimiter, agentPoll: agentPollLimiter, models: modelsLimiter },
  agentService,
  log = console,
} = {}) {
  const router = express.Router();
  // V2-T: the run's wall-clock cap and the per-call timeouts come from the environment (src/config/runtime.js).
  const cfg = runtimeConfig();
  const agent = agentService ?? createAgentService({
    gemini, catalog, pacer, keyStore, runner, account, log,
    caps: { ...AGENT_CAPS, wallClockMs: cfg.agentTimeoutMs },
    timeouts: { extractMs: cfg.extractTimeoutMs, analyzeMs: cfg.analyzeTimeoutMs, geminiMs: cfg.geminiTimeoutMs },
  });

  /**
   * POST /api/ai/chat (Ask)
   * Proxies one chat message to Gemini with the user's stored encrypted key (optional `apiKeyId`), switching to
   * the user's next key on a 429.
   *
   * Body: { message: string, code?: string, isSocratic?: boolean, apiKeyId?: string }
   * Response: { reply: string, switchedToKey?: string }
   */
  router.post('/chat', ...auth, catchAsync(async (req, res) => {
    const { message, code, isSocratic, apiKeyId } = req.body || {};

    if (typeof message !== 'string' || message.trim().length === 0) {
      throw new AppError('`message` is required and must be a non-empty string', 400);
    }

    // 1. Fetch all active Gemini keys for this user
    const allKeys = await keyStore.listKeys(req.localUser.id);
    if (!allKeys || allKeys.length === 0) throw noKeyError();

    // 2. Pick the requested key (by apiKeyId) or default to most recent
    const primaryKey = (apiKeyId ? allKeys.find(k => String(k.id) === String(apiKeyId)) : undefined) || allKeys[0];

    // Keys to try: primary first, then the rest for auto-switching
    const keyQueue = [primaryKey, ...allKeys.filter(k => k.id !== primaryKey.id)];

    // 3. Pull struggle metrics for this user.
    // user_struggle_log is keyed by the Keycloak sub (see practice.js), not by users.id.
    const rows = await struggleRows(getUser(req)?.sub);
    const struggleLines = rows.length === 0
      ? '- (none yet)'
      : rows.map(r => {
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
    let lastSecret;
    let lastModel;
    let switchedToKeyLabel = null;

    for (let i = 0; i < keyQueue.length; i++) {
      const keyRow = keyQueue[i];
      let key;
      try {
        key = keyStore.decrypt(keyRow);
      } catch {
        log.error(`[ai/chat] Decrypt failure for key id ${keyRow.id}`);
        continue; // skip this key and try the next
      }

      let model = key.model;
      if (!model) {
        // No stored model: the recommended one among those the key offers (cached), else the built-in default.
        model = await catalog.forKey(key.secret).then(c => defaultModelFrom(c.models), () => defaultModelFrom(null));
      }
      lastSecret = key.secret;
      lastModel = model;
      log.log(`[ai/chat] Trying key "${keyRow.label}" (id: ${keyRow.id})`);

      pacer.record(key.id, model);
      geminiResult = await gemini.generate({
        secret: key.secret,
        model,
        body: { contents: [{ role: 'user', parts: [{ text: fullPrompt }] }] },
      });

      if (geminiResult.ok) {
        usedKey = keyRow;
        if (i > 0) switchedToKeyLabel = keyRow.label; // we switched
        break;
      }

      if (geminiResult.status === 429) {
        pacer.note429(key.id, model, geminiResult.retryAfterS);
        log.warn(`[ai/chat] Key "${keyRow.label}" hit rate limit (429). ${i + 1 < keyQueue.length ? 'Switching to next key...' : 'No more keys to try.'}`);
        continue; // try next key
      }

      // Non-429 error — don't retry
      break;
    }

    // 6. Handle final result
    if (!geminiResult) {
      throw new AppError('Your API keys could not be read on the server. Remove them and add them again in Settings.', 500, 'KEY_UNREADABLE');
    }
    if (!geminiResult.ok) {
      const err = geminiFailure(geminiResult, { model: lastModel, secret: lastSecret });
      if (err.code === 'GEMINI_RATE_LIMITED' && keyQueue.length > 1) {
        err.message = `All ${keyQueue.length} API keys hit Gemini's limit. ${err.message}`;
      }
      if (err.code === 'GEMINI_ERROR') {
        log.error(`[ai/chat] Gemini ${geminiResult.status}: ${redact(JSON.stringify(geminiResult.data || ''), lastSecret).slice(0, 300)}`);
      }
      throw err;
    }

    // 7. Increment usage count for the used key
    await Promise.resolve(keyStore.incrementUsage(usedKey.id, 1)).catch(() => {});

    // 8. Extract reply (skip thought parts)
    const parts = geminiResult.data?.candidates?.[0]?.content?.parts || [];
    const reply = parts.filter(p => typeof p?.text === 'string' && !p.thought).map(p => p.text).join('');
    if (!reply) {
      log.error(`[ai/chat] Unexpected Gemini response shape: ${redact(JSON.stringify(geminiResult.data), lastSecret).slice(0, 500)}`);
      throw new AppError('Unexpected Gemini response shape', 502);
    }

    const responsePayload = { reply };
    if (switchedToKeyLabel) {
      responsePayload.switchedToKey = switchedToKeyLabel;
      log.log(`[ai/chat] Auto-switched to key: "${switchedToKeyLabel}"`);
    }

    res.json(responsePayload);
  }));

  /**
   * Model list for Settings (V2-F7, 1b): `{ source: 'live' | 'fallback', models: [{ id, displayName, tier,
   * recommended }], reason? }`. Text models that support generateContent only; see gemini.js catalogFromList.
   *
   * POST /api/ai/models { key }   a key being added: validated against Google and never stored or logged.
   *                               An invalid key → 422 INVALID_API_KEY.
   * GET  /api/ai/models?apiKeyId= a saved key. The response adds `storedModel` and `storedModelAvailable`
   *                               (false when Google no longer offers it, e.g. gemini-2.0-flash).
   */
  router.post('/models', ...auth, limiters.models, catchAsync(async (req, res) => {
    const key = req.body?.key;
    if (typeof key !== 'string' || key.trim().length < 10 || key.length > MAX_KEY_CHARS || /\s/.test(key.trim())) {
      throw invalid('Paste a Gemini API key (from Google AI Studio).');
    }
    const result = await catalog.forKey(key.trim());
    res.set('Cache-Control', 'no-store');
    res.json(result);
  }));

  router.get('/models', ...auth, limiters.models, catchAsync(async (req, res) => {
    const user = requireLocalUser(req);
    const apiKeyId = req.query.apiKeyId;
    if (apiKeyId !== undefined && (typeof apiKeyId !== 'string' || apiKeyId.length > 64)) throw invalid('`apiKeyId` must be a key id.');
    const key = await keyStore.pickKey(user.id, apiKeyId);
    if (apiKeyId !== undefined && String(key.id) !== String(apiKeyId)) throw new AppError('API key not found', 404, 'KEY_NOT_FOUND');
    const result = await catalog.forKey(key.secret);
    const storedModelAvailable = !key.model || result.source !== 'live' || result.models.some(m => m.id === key.model);
    res.set('Cache-Control', 'no-store');
    res.json({ ...result, apiKeyId: key.id, storedModel: key.model, storedModelAvailable });
  }));

  /**
   * Agent mode (V2-F7, spec §10). Polling transport (F7-3).
   *   POST   /api/ai/agent         { goal, fileText, fileName, documentVersion, apiKeyId?, selectedCircuit? } → 202 run view
   *   GET    /api/ai/agent/:runId  → { runId, status, steps[], proposal?, verification?, usage, explanation?, reason? }
   *   DELETE /api/ai/agent/:runId  cancels (the loop stops at the next step; in-flight calls are aborted)
   * Errors: 409 AGENT_BUSY (one active run per user), 404 AGENT_NOT_FOUND (unknown, expired or someone else's).
   */
  router.post('/agent', ...auth, limiters.agentStart, catchAsync(async (req, res) => {
    const user = requireLocalUser(req);
    const input = agentInput(req.body);
    const view = agent.start(user, input);
    res.status(202).json(view);
  }));

  router.get('/agent/:runId', ...auth, limiters.agentPoll, catchAsync(async (req, res) => {
    const user = requireLocalUser(req);
    res.set('Cache-Control', 'no-store');
    res.json(agent.get(user, req.params.runId));
  }));

  router.delete('/agent/:runId', ...auth, limiters.agentPoll, catchAsync(async (req, res) => {
    const user = requireLocalUser(req);
    res.json(agent.cancel(user, req.params.runId));
  }));

  router.agent = agent;
  return router;
}

export { RATE_LIMIT_MESSAGE };
export default createAiRouter();
