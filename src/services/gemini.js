import crypto from 'node:crypto';
import { AppError } from '../middleware/errorHandler.js';
import { runtimeConfig } from '../config/runtime.js';

/**
 * Gemini client (V2-F7), shared by Ask (`/api/ai/chat`) and Agent (`/api/ai/agent`).
 *
 * - The API key goes in the `x-goog-api-key` header, never in a URL, so it cannot end up in a proxy log, a
 *   fetch error or a stack trace. Every message that reaches a log line or an error envelope goes through
 *   `redact()` as a second line of defence.
 * - `listModels()` asks Google which models the key offers (`models.list`), and `catalogFromList()` turns that
 *   into the Settings dropdown: text models only, a free-tier hint per model and one recommended default.
 * - `geminiFailure()` maps a failed call to an AppError with a clear message (rate limit, retired model,
 *   rejected key, network).
 * - `createPacer()` keeps one agent run under the free tier's per-minute limit.
 *
 * `createGeminiClient({ baseUrl, fetchImpl })` exists so tests can point the client at a fake Gemini; the
 * routes use the default client (Google's public endpoint).
 */

export const GEMINI_API_BASE = 'https://generativelanguage.googleapis.com/v1beta';
/** The default per-request timeout; the effective one is `GEMINI_TIMEOUT_MS` from the environment (V2-T, src/config/runtime.js). */
export const GEMINI_TIMEOUT_MS = 30_000;
const MAX_MODEL_PAGES = 5;

/**
 * Verified with `models.list` on the user's key on 2026-11-22 (V2-F7 build). Used only when listing fails for a
 * network reason, and as the default when listing is impossible. Newest stable Flash-Lite first: the free tier
 * allows far more requests per day for Flash-Lite than for Flash.
 */
export const FALLBACK_MODELS = [
  { id: 'gemini-3.5-flash-lite', displayName: 'Gemini 3.5 Flash Lite', tier: 'free-likely', recommended: true },
  { id: 'gemini-3.1-flash-lite', displayName: 'Gemini 3.1 Flash Lite', tier: 'free-likely', recommended: false },
  { id: 'gemini-2.5-flash-lite', displayName: 'Gemini 2.5 Flash-Lite', tier: 'free-likely', recommended: false },
  { id: 'gemini-3.8-flash', displayName: 'Gemini 3.8 Flash', tier: 'free-likely', recommended: false },
  { id: 'gemini-3.5-flash', displayName: 'Gemini 3.5 Flash', tier: 'free-likely', recommended: false },
  { id: 'gemini-2.5-flash', displayName: 'Gemini 2.5 Flash', tier: 'free-likely', recommended: false },
];
export const DEFAULT_GEMINI_MODEL = FALLBACK_MODELS[0].id;

// ── Redaction ───────────────────────────────────────────────────────────────

// Google API keys look like "AIza" + 35 characters.
const GOOGLE_KEY_RE = /AIza[0-9A-Za-z_-]{35}/g;

/** `text` with `secret` (and anything shaped like a Google API key) replaced by "[redacted]". */
export function redact(text, secret) {
  let out = String(text ?? '');
  if (typeof secret === 'string' && secret.length >= 8) out = out.split(secret).join('[redacted]');
  return out.replace(GOOGLE_KEY_RE, '[redacted]');
}

// ── HTTP ────────────────────────────────────────────────────────────────────

/** Seconds from a 429: the `Retry-After` header, else the body's google.rpc.RetryInfo `retryDelay` ("37s"). */
function retryAfterSeconds(headers, body) {
  const header = Number.parseInt(headers?.get?.('retry-after') ?? '', 10);
  if (Number.isFinite(header) && header >= 0) return header;
  const info = (body?.error?.details || []).find(d => typeof d?.retryDelay === 'string');
  const m = info ? /^(\d+(?:\.\d+)?)s$/.exec(info.retryDelay) : null;
  return m ? Math.ceil(Number(m[1])) : undefined;
}

/** The `reason` of a google.rpc.ErrorInfo detail, e.g. 'API_KEY_INVALID'. */
function errorReason(body) {
  const info = (body?.error?.details || []).find(d => typeof d?.reason === 'string');
  return info?.reason;
}

export function createGeminiClient({ baseUrl = GEMINI_API_BASE, fetchImpl = (...a) => fetch(...a) } = {}) {
  /**
   * One HTTP call. Never throws: `{ ok, status, data, retryAfterS?, reason?, aborted? }`. `status` is 502 for a
   * network failure and 504 for the timeout; `aborted` is set when the caller's `signal` fired.
   */
  async function request(path, { secret, method = 'GET', body, signal, timeoutMs = runtimeConfig().geminiTimeoutMs }) {
    const controller = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; controller.abort(); }, Math.max(1, timeoutMs));
    const onAbort = () => controller.abort();
    if (signal?.aborted) controller.abort(); else signal?.addEventListener('abort', onAbort, { once: true });
    try {
      let resp;
      try {
        resp = await fetchImpl(`${baseUrl}${path}`, {
          method,
          headers: { 'x-goog-api-key': secret, ...(body ? { 'Content-Type': 'application/json' } : {}) },
          body: body ? JSON.stringify(body) : undefined,
          signal: controller.signal,
        });
      } catch {
        if (signal?.aborted) return { ok: false, status: 499, data: null, aborted: true };
        return { ok: false, status: timedOut ? 504 : 502, data: null };
      }
      const data = await resp.json().catch(() => null);
      if (signal?.aborted) return { ok: false, status: 499, data: null, aborted: true };
      if (timedOut) return { ok: false, status: 504, data: null };
      if (!resp.ok) {
        return { ok: false, status: resp.status, data, retryAfterS: retryAfterSeconds(resp.headers, data), reason: errorReason(data) };
      }
      return { ok: true, status: resp.status, data };
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', onAbort);
    }
  }

  return {
    /** `models/{model}:generateContent` with the given request body. */
    generate({ secret, model, body, signal, timeoutMs }) {
      return request(`/models/${encodeURIComponent(model)}:generateContent`, { secret, method: 'POST', body, signal, timeoutMs });
    },

    /** `models.list`, every page: `{ ok, models? , status, reason? }`. */
    async listModels({ secret, signal, timeoutMs = 15_000 }) {
      const models = [];
      let pageToken = '';
      for (let page = 0; page < MAX_MODEL_PAGES; page++) {
        const query = `?pageSize=1000${pageToken ? `&pageToken=${encodeURIComponent(pageToken)}` : ''}`;
        const res = await request(`/models${query}`, { secret, signal, timeoutMs });
        if (!res.ok) return res;
        models.push(...(Array.isArray(res.data?.models) ? res.data.models : []));
        pageToken = typeof res.data?.nextPageToken === 'string' ? res.data.nextPageToken : '';
        if (!pageToken) break;
      }
      return { ok: true, status: 200, models };
    },
  };
}

export const geminiClient = createGeminiClient();

// ── Failures → AppError ─────────────────────────────────────────────────────

export const RATE_LIMIT_MESSAGE = 'Gemini free-tier limit reached for this model; wait or switch to Flash-Lite.';

export const modelUnavailableMessage = (model) =>
  `Model "${model}" is no longer available. Choose another in Settings (AI API Keys).`;

/** A Gemini answer that means "this model does not exist (any more) for this key". */
function isModelGone(result) {
  if (result.status === 404) return true;
  const msg = String(result.data?.error?.message || '');
  return result.status === 400 && /model.*(not found|is not supported|no longer available)/i.test(msg);
}

/** A Gemini answer that means "this key is not valid". */
export function isInvalidKey(result) {
  return result.reason === 'API_KEY_INVALID'
    || (result.status === 400 && /api key not valid/i.test(String(result.data?.error?.message || '')))
    || result.status === 401 || result.status === 403;
}

/**
 * The AppError for a failed `generate()`. Never 401/403 (the extension reads those as "signed out").
 *   429 GEMINI_RATE_LIMITED  (Retry-After passed on when Google gave one)
 *   422 MODEL_UNAVAILABLE    the key's model is retired or unknown
 *   422 INVALID_API_KEY      Google rejected the key
 *   504 GEMINI_TIMEOUT / 502 GEMINI_UNAVAILABLE / 502 GEMINI_ERROR
 */
export function geminiFailure(result, { model, secret } = {}) {
  if (result.status === 429) {
    const s = result.retryAfterS;
    return new AppError(RATE_LIMIT_MESSAGE + (Number.isFinite(s) ? ` Try again in ${s} s.` : ''), 429, 'GEMINI_RATE_LIMITED',
      Number.isFinite(s) ? { 'Retry-After': String(s) } : undefined);
  }
  if (isInvalidKey(result)) {
    return new AppError('Google rejected this Gemini API key. Check it in AI Studio, then add it again in Settings.', 422, 'INVALID_API_KEY');
  }
  if (isModelGone(result)) return new AppError(modelUnavailableMessage(model), 422, 'MODEL_UNAVAILABLE');
  if (result.status === 504) return new AppError('Gemini request timed out (504). Your prompt may be too long.', 504, 'GEMINI_TIMEOUT');
  if (result.status === 502 && !result.data) {
    return new AppError('Failed to reach Gemini API (502). Check your internet connection.', 502, 'GEMINI_UNAVAILABLE');
  }
  const geminiMsg = redact(String(result.data?.error?.message || ''), secret).slice(0, 200);
  return new AppError(`Gemini API error (${result.status})${geminiMsg ? ': ' + geminiMsg : ''}`, 502, 'GEMINI_ERROR');
}

// ── Model catalog (Settings dropdown) ───────────────────────────────────────

/**
 * Text models only, by an allowlist of id shapes: `gemini-<version>-flash-lite|flash|pro[-preview]` (an optional
 * `-MM-YYYY` snapshot suffix) and the moving aliases `gemini-flash-latest` etc. That leaves out embedding, TTS,
 * image, live/audio, transcribe, robotics, computer-use and unannounced codename models, none of which suit chat
 * with function calling.
 */
const VERSIONED_RE = /^gemini-(\d+(?:\.\d+)?)-(flash-lite|flash|pro)(-preview)?(-\d{2}-\d{4})?$/;
const ALIAS_RE = /^gemini-(flash-lite|flash|pro)-latest$/;
const CLASS_ORDER = { 'flash-lite': 0, flash: 1, pro: 2 };

/**
 * `[{ id, displayName, tier, recommended }]` from raw `models.list` entries. Tier (a hint; Google publishes no
 * fixed free-tier numbers): stable Flash and Flash-Lite are `free-likely`, Pro and preview models `paid`.
 * Recommended: the newest stable Flash-Lite (else the newest stable Flash). Order: free first (Flash-Lite, then
 * Flash, newest first; aliases after the versioned ids), then paid.
 */
export function catalogFromList(rawModels) {
  const out = [];
  const seen = new Set();
  for (const m of Array.isArray(rawModels) ? rawModels : []) {
    const id = String(m?.name || '').replace(/^models\//, '');
    if (seen.has(id) || !(m?.supportedGenerationMethods || []).includes('generateContent')) continue;
    const v = VERSIONED_RE.exec(id);
    const a = v ? null : ALIAS_RE.exec(id);
    if (!v && !a) continue;
    seen.add(id);
    const cls = v ? v[2] : a[1];
    const preview = !!(v && (v[3] || v[4]));
    const tier = cls === 'pro' || preview ? 'paid' : 'free-likely';
    out.push({
      id,
      displayName: typeof m.displayName === 'string' && m.displayName.trim() ? m.displayName.trim().slice(0, 80) : id,
      tier,
      recommended: false,
      _cls: CLASS_ORDER[cls],
      _version: v ? Number(v[1]) : -1,
      _stable: !preview,
      _alias: !!a,
    });
  }
  out.sort((x, y) => (x.tier === y.tier ? 0 : x.tier === 'paid' ? 1 : -1)
    || x._cls - y._cls
    || (x._alias - y._alias)
    || y._version - x._version
    || x.id.localeCompare(y.id));
  const pick = out.find(m => m._stable && !m._alias && m._cls === 0) || out.find(m => m._stable && !m._alias && m._cls === 1);
  if (pick) pick.recommended = true;
  return out.map(({ id, displayName, tier, recommended }) => ({ id, displayName, tier, recommended }));
}

/** The id to use when a key has no stored model: the catalog's recommended one, else the built-in default. */
export function defaultModelFrom(catalog) {
  return (catalog || []).find(m => m.recommended)?.id || DEFAULT_GEMINI_MODEL;
}

/**
 * models.list with a 1 h cache per key (keyed by a SHA-256 of the key, never the key itself).
 * Resolves to `{ source: 'live', models }`, `{ source: 'fallback', models, reason }` (network trouble), or
 * rejects with 422 INVALID_API_KEY / 429 GEMINI_RATE_LIMITED / 502 GEMINI_ERROR.
 */
export function createModelCatalog({ client = geminiClient, ttlMs = 60 * 60 * 1000, now = () => Date.now(), maxEntries = 200 } = {}) {
  const cache = new Map();
  return {
    async forKey(secret, { signal } = {}) {
      const hash = crypto.createHash('sha256').update(String(secret)).digest('hex');
      const hit = cache.get(hash);
      if (hit && now() - hit.at < ttlMs) return hit.value;
      const res = await client.listModels({ secret, signal });
      if (res.ok) {
        const value = { source: 'live', models: catalogFromList(res.models) };
        cache.delete(hash);
        cache.set(hash, { at: now(), value });
        while (cache.size > maxEntries) cache.delete(cache.keys().next().value);
        return value;
      }
      if (res.aborted) throw new AppError('Request cancelled', 499, 'CLIENT_CLOSED');
      if (isInvalidKey(res)) throw geminiFailure(res, { secret });
      if (res.status === 429) throw geminiFailure(res, { secret });
      if (res.status === 502 || res.status === 504 || res.status >= 500) {
        return { source: 'fallback', models: FALLBACK_MODELS.map(m => ({ ...m })), reason: 'Google could not be reached, so this is a built-in list.' };
      }
      throw geminiFailure(res, { secret });
    },
    clear() { cache.clear(); },
  };
}

export const modelCatalog = createModelCatalog();

// ── Free-tier pacing ────────────────────────────────────────────────────────

/**
 * Assumed requests per minute (Google publishes no fixed numbers; late-2026 reports: Flash-Lite ≈ 15/min,
 * Flash ≈ 5/min). Anything else is treated like Flash. Overridable with GEMINI_RPM_FLASH_LITE / GEMINI_RPM_OTHER
 * (V2-T, e.g. for a paid tier).
 */
export function perMinuteLimit(model, cfg = runtimeConfig()) {
  const id = String(model || '');
  if (/flash-lite/.test(id)) return cfg.geminiRpmFlashLite;
  return cfg.geminiRpmOther;
}

/**
 * Sliding one-minute window of model calls per key + model, in this process. `acquire()` waits until another call
 * fits (or rejects with `{ code: 'PACE_DEADLINE' }` when the wait would pass `deadline`); `note429()` blocks the
 * pair until Google's retry delay is over. Ask records its calls too, so a run started right after a few Ask
 * messages still paces correctly.
 */
export function createPacer({ now = () => Date.now(), sleep = defaultSleep, limitFor = perMinuteLimit } = {}) {
  const windows = new Map();   // `${keyId}|${model}` → { calls: number[], blockedUntil }
  const entry = (keyId, model) => {
    const k = `${keyId}|${model}`;
    if (!windows.has(k)) windows.set(k, { calls: [], blockedUntil: 0 });
    return windows.get(k);
  };
  const waitFor = (e, limit, t) => {
    e.calls = e.calls.filter(c => t - c < 60_000);
    let until = e.blockedUntil > t ? e.blockedUntil : t;
    if (e.calls.length >= limit) until = Math.max(until, e.calls[e.calls.length - limit] + 60_000);
    return until - t;
  };
  return {
    /** Milliseconds until the next call fits (0 = now). */
    delayFor(keyId, model) { return waitFor(entry(keyId, model), limitFor(model), now()); },
    async acquire(keyId, model, { signal, deadline = Infinity } = {}) {
      const e = entry(keyId, model);
      for (;;) {
        const wait = waitFor(e, limitFor(model), now());
        if (wait <= 0) { e.calls.push(now()); return 0; }
        if (now() + wait > deadline) throw Object.assign(new Error('pace wait past the deadline'), { code: 'PACE_DEADLINE', waitMs: wait });
        await sleep(wait, signal);
        if (signal?.aborted) throw Object.assign(new Error('aborted'), { code: 'ABORTED' });
      }
    },
    record(keyId, model) { entry(keyId, model).calls.push(now()); },
    note429(keyId, model, retryAfterS) {
      const e = entry(keyId, model);
      e.blockedUntil = Math.max(e.blockedUntil, now() + 1000 * (Number.isFinite(retryAfterS) ? retryAfterS : 60));
    },
  };
}

function defaultSleep(ms, signal) {
  return new Promise((resolve) => {
    const t = setTimeout(done, ms);
    function done() { clearTimeout(t); signal?.removeEventListener('abort', done); resolve(); }
    signal?.addEventListener('abort', done, { once: true });
  });
}

export const pacer = createPacer();
