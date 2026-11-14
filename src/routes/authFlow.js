import express from 'express';
import { createHash, randomBytes } from 'node:crypto';
import { AppError, catchAsync } from '../middleware/errorHandler.js';
import { authFlowLimiter, refreshLimiter } from '../middleware/rateLimit.js';

/**
 * Sign-in token flow for the VS Code extension (V2-AUTH):
 *
 *   GET  /login     validate the loopback redirect, store state + PKCE verifier in
 *                   Redis, send the browser to Keycloak (offline_access requested)
 *   GET  /callback  single-use state, code exchange, tokens parked under a
 *                   one-time code, browser sent to <redirect>?code=<code>
 *   POST /exchange  { code } -> tokens, once
 *   POST /refresh   { refreshToken } -> new tokens (the client secret stays here)
 *   POST /logout    { refreshToken } -> ends the Keycloak (and offline) session
 *
 * Tokens never appear in a URL, in a log line or in an error body. Request
 * bodies of /exchange, /refresh and /logout carry secrets: nothing here echoes
 * them, and the error handler logs only the method, path and message.
 *
 * Factory so tests can inject a fake Redis store, a fake Keycloak and tiny
 * rate limits.
 */

const KEYCLOAK_TIMEOUT_MS = 10_000;
const MAX_TOKEN_CHARS = 8192;
const RANDOM_RE = /^[A-Za-z0-9_-]{20,128}$/;       // state, code (base64url of 32 random bytes = 43)
const NONCE_RE = /^[A-Za-z0-9_-]{16,128}$/;
const OAUTH_ERROR_RE = /^[a-z_]{1,40}$/;           // `error` field of a Keycloak reply: safe to log

const b64url = (buf) => buf.toString('base64url');
const randomToken = () => b64url(randomBytes(32));  // 256 bits
const noStore = (res) => res.set('Cache-Control', 'no-store');

/**
 * The extension's loopback callback, or null. Only `http://127.0.0.1:<port>/…`
 * and `http://localhost:<port>/…` with an explicit port are accepted; anything
 * else (other hosts, https, javascript:, credentials, no port) is refused so a
 * crafted login link can't send tokens elsewhere. The parsed URL is what gets
 * stored and redirected to, never the raw string.
 */
export function parseLoopbackRedirect(raw) {
  if (typeof raw !== 'string' || raw.length === 0 || raw.length > 512) return null;
  let url;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  if (url.protocol !== 'http:') return null;
  if (url.hostname !== '127.0.0.1' && url.hostname !== 'localhost') return null;
  // WHATWG URL drops a default port, so `http://localhost:80/` reads as "no port": refused too.
  if (url.port === '') return null;
  if (url.username || url.password || url.hash) return null;
  return url;
}

function keycloakConfig(env) {
  const base = `${env.KEYCLOAK_URL}/realms/${env.KEYCLOAK_REALM}/protocol/openid-connect`;
  return {
    authUrl: `${base}/auth`,
    tokenUrl: `${base}/token`,
    logoutUrl: `${base}/logout`,
    revokeUrl: `${base}/revoke`,
    clientId: env.KEYCLOAK_CLIENT_ID,
    clientSecret: env.KEYCLOAK_CLIENT_SECRET || '',
    // Registered in the realm as a valid redirect URI: keep `localhost`.
    callbackUrl: `http://localhost:${env.PORT || 3000}/api/auth/callback`,
  };
}

/**
 * POSTs a form to Keycloak. Resolves `{ status, json }` for any HTTP answer
 * (json is {} when the body isn't JSON); rejects when Keycloak is unreachable.
 */
async function postForm(fetchImpl, url, params) {
  const res = await fetchImpl(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded', Accept: 'application/json' },
    body: new URLSearchParams(params).toString(),
    signal: AbortSignal.timeout(KEYCLOAK_TIMEOUT_MS),
  });
  let json = {};
  try {
    json = await res.json();
  } catch { /* empty or non-JSON body */ }
  return { status: res.status, json: json && typeof json === 'object' ? json : {} };
}

/** Name of a Keycloak error reply, safe to log (never its description). */
const errorName = (json) => (typeof json.error === 'string' && OAUTH_ERROR_RE.test(json.error) ? json.error : 'unknown');

const unavailable = () =>
  new AppError('The sign-in service is unavailable. Please try again shortly.', 502, 'AUTH_UNAVAILABLE');

function requireBody(req) {
  const body = req.body;
  if (body === null || typeof body !== 'object' || Array.isArray(body)) {
    throw new AppError('Request body must be a JSON object.', 400, 'VALIDATION_ERROR');
  }
  return body;
}

function requireRefreshToken(req) {
  const { refreshToken } = requireBody(req);
  if (typeof refreshToken !== 'string' || refreshToken.length === 0 || refreshToken.length > MAX_TOKEN_CHARS) {
    throw new AppError('`refreshToken` is required and must be a string.', 400, 'VALIDATION_ERROR');
  }
  return refreshToken;
}

// ── HTML pages ──────────────────────────────────────────────────────────────

const escapeHtml = (s) =>
  String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

/** JSON for an inline <script>: `<` is escaped so no string can close the tag. */
const jsString = (s) => JSON.stringify(String(s)).replace(/</g, '\\u003c');

function pageHtml({ heading, message, redirectTo }) {
  return `<!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8">
      <title>Quantum Studio – ${escapeHtml(heading)}</title>
      <style>
        body { font-family: system-ui, sans-serif; display: flex; flex-direction: column;
               align-items: center; justify-content: center; height: 100vh; margin: 0;
               background: #1e1e2e; color: #cdd6f4; }
        h1 { font-size: 2rem; } p { opacity: 0.6; } a { color: #89b4fa; }
      </style>
    </head>
    <body>
      <h1>${escapeHtml(heading)}</h1>
      <p>${escapeHtml(message)}</p>${redirectTo
    ? `
      <p><a href="${escapeHtml(redirectTo)}">Click here if VS Code does not open.</a></p>
      <script>
        window.location.replace(${jsString(redirectTo)});
        setTimeout(() => window.close(), 3000);
      </script>`
    : ''}
    </body>
    </html>`;
}

/** A page that must not be cached, referred from, or run anything but its own inline script. */
function sendPage(res, status, content) {
  res.status(status)
    .set({
      'Cache-Control': 'no-store',
      'Referrer-Policy': 'no-referrer',
      'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'",
    })
    .type('html')
    .send(pageHtml(content));
}

const FAILED = { heading: 'Sign-in failed', message: 'Return to VS Code and try signing in again.' };

// ── Router ──────────────────────────────────────────────────────────────────

/**
 * @param {object} deps
 * @param {{putState, takeState, putCode, takeCode}} deps.store  see services/authStore.js
 * @param {object} [deps.env]        defaults to process.env (read once, when the router is built)
 * @param {typeof fetch} [deps.fetchImpl]
 * @param {{ flow?: Function, refresh?: Function }} [deps.limiters]
 */
export function createAuthFlowRouter({ store, env = process.env, fetchImpl = fetch, limiters = {} }) {
  const kc = keycloakConfig(env);
  const flowLimiter = limiters.flow ?? authFlowLimiter;
  const refreshRateLimiter = limiters.refresh ?? refreshLimiter;
  const router = express.Router();

  /**
   * GET /login?redirect=<loopback url>&nonce=<n>
   * `nonce` (optional) is stored with the state and handed back on the final
   * redirect so the extension can tell the answer belongs to its own attempt.
   */
  router.get('/login', flowLimiter, catchAsync(async (req, res) => {
    const redirect = parseLoopbackRedirect(req.query.redirect);
    if (!redirect) {
      throw new AppError(
        '`redirect` must be an http://127.0.0.1:<port>/… or http://localhost:<port>/… URL.',
        400,
        'VALIDATION_ERROR',
      );
    }
    const nonce = req.query.nonce;
    if (nonce !== undefined && (typeof nonce !== 'string' || !NONCE_RE.test(nonce))) {
      throw new AppError('`nonce` must be 16-128 URL-safe characters.', 400, 'VALIDATION_ERROR');
    }

    const state = randomToken();
    const verifier = randomToken();
    await store.putState(state, { redirect: redirect.href, nonce: nonce ?? null, verifier });

    const authUrl = new URL(kc.authUrl);
    authUrl.search = new URLSearchParams({
      client_id: kc.clientId,
      redirect_uri: kc.callbackUrl,
      response_type: 'code',
      scope: 'openid profile email offline_access',
      state,
      code_challenge: b64url(createHash('sha256').update(verifier).digest()),
      code_challenge_method: 'S256',
    }).toString();

    res.redirect(authUrl.toString());
  }));

  /**
   * GET /callback?code=…&state=…  (Keycloak redirects the browser here)
   * Exchanges the code, parks the tokens under a one-time code and sends the
   * browser to the extension's loopback server with only that code.
   */
  router.get('/callback', flowLimiter, catchAsync(async (req, res) => {
    const { code, state, error } = req.query;
    if (typeof state !== 'string' || !RANDOM_RE.test(state)) {
      return sendPage(res, 400, { heading: 'Sign-in link not valid', message: 'Return to VS Code and sign in again.' });
    }
    // Single use: the state is consumed even if the rest fails.
    const record = await store.takeState(state);
    if (!record || typeof record.redirect !== 'string' || typeof record.verifier !== 'string') {
      return sendPage(res, 400, {
        heading: 'Sign-in link expired',
        message: 'This sign-in link is invalid, already used or expired. Return to VS Code and sign in again.',
      });
    }

    const back = new URL(record.redirect);
    if (record.nonce) back.searchParams.set('nonce', record.nonce);

    // The user cancelled or Keycloak refused: tell the extension so it stops waiting.
    if (error !== undefined || typeof code !== 'string' || code.length === 0 || code.length > 2048) {
      back.searchParams.set('error', 'login_failed');
      return sendPage(res, 400, { ...FAILED, redirectTo: back.toString() });
    }

    let result;
    try {
      result = await postForm(fetchImpl, kc.tokenUrl, {
        grant_type: 'authorization_code',
        client_id: kc.clientId,
        client_secret: kc.clientSecret,
        redirect_uri: kc.callbackUrl,
        code,
        code_verifier: record.verifier,
      });
    } catch {
      console.error('[auth/callback] Keycloak token endpoint unreachable.');
      return sendPage(res, 502, { heading: 'Sign-in unavailable', message: 'The sign-in service is unreachable. Return to VS Code and try again.' });
    }

    const tokens = result.json;
    if (result.status !== 200 || typeof tokens.access_token !== 'string') {
      console.error(`[auth/callback] Token exchange failed: HTTP ${result.status} (${errorName(tokens)}).`);
      return sendPage(res, 500, FAILED);
    }
    if (typeof tokens.refresh_token !== 'string') {
      console.error('[auth/callback] Keycloak issued no refresh token: is offline_access an optional scope of the client?');
      return sendPage(res, 500, FAILED);
    }

    const oneTimeCode = randomToken();
    await store.putCode(oneTimeCode, {
      accessToken: tokens.access_token,
      refreshToken: tokens.refresh_token,
      expiresIn: Number(tokens.expires_in) || 0,
      refreshExpiresIn: Number(tokens.refresh_expires_in) || 0,
    });

    back.searchParams.set('code', oneTimeCode);
    return sendPage(res, 200, {
      heading: '✅ Signed in!',
      message: 'Returning to VS Code…',
      redirectTo: back.toString(),
    });
  }));

  /** POST /exchange { code } -> the tokens parked by /callback, exactly once. */
  router.post('/exchange', flowLimiter, catchAsync(async (req, res) => {
    const { code } = requireBody(req);
    const invalid = () => new AppError('This sign-in code is invalid or has expired.', 400, 'INVALID_AUTH_CODE');
    if (typeof code !== 'string' || !RANDOM_RE.test(code)) throw invalid();

    const tokens = await store.takeCode(code);
    if (!tokens) throw invalid();
    noStore(res).json(tokens);
  }));

  /** POST /refresh { refreshToken } -> fresh tokens. */
  router.post('/refresh', refreshRateLimiter, catchAsync(async (req, res) => {
    const refreshToken = requireRefreshToken(req);

    let result;
    try {
      result = await postForm(fetchImpl, kc.tokenUrl, {
        grant_type: 'refresh_token',
        client_id: kc.clientId,
        client_secret: kc.clientSecret,
        refresh_token: refreshToken,
      });
    } catch {
      console.error('[auth/refresh] Keycloak token endpoint unreachable.');
      throw unavailable();
    }

    const tokens = result.json;
    if (result.status === 200 && typeof tokens.access_token === 'string') {
      return noStore(res).json({
        accessToken: tokens.access_token,
        // Keycloak may rotate the refresh token; if it sent none the old one stays valid.
        refreshToken: typeof tokens.refresh_token === 'string' ? tokens.refresh_token : refreshToken,
        expiresIn: Number(tokens.expires_in) || 0,
        refreshExpiresIn: Number(tokens.refresh_expires_in) || 0,
      });
    }
    if (result.status === 400 && tokens.error === 'invalid_grant') {
      throw new AppError('Your sign-in has expired. Please sign in again.', 401, 'REFRESH_EXPIRED');
    }
    // Anything else (5xx, invalid_client = our misconfiguration, odd replies) is not the user's
    // fault: the client must keep its tokens and retry later.
    console.error(`[auth/refresh] Keycloak refused the refresh: HTTP ${result.status} (${errorName(tokens)}).`);
    throw unavailable();
  }));

  /**
   * POST /logout { refreshToken } -> 204. Ends the Keycloak session behind the
   * token (back-channel, no browser). For an offline token the logout endpoint
   * removes the offline session, and the revocation call afterwards makes sure
   * of it. 204 also when Keycloak no longer knows the token.
   */
  router.post('/logout', flowLimiter, catchAsync(async (req, res) => {
    const refreshToken = requireRefreshToken(req);
    const credentials = { client_id: kc.clientId, client_secret: kc.clientSecret };

    try {
      const out = await postForm(fetchImpl, kc.logoutUrl, { ...credentials, refresh_token: refreshToken });
      if (out.status >= 500) console.error(`[auth/logout] Keycloak logout answered HTTP ${out.status}.`);
    } catch {
      console.error('[auth/logout] Keycloak logout endpoint unreachable.');
      throw unavailable();
    }

    try {
      const out = await postForm(fetchImpl, kc.revokeUrl, {
        ...credentials,
        token: refreshToken,
        token_type_hint: 'refresh_token',
      });
      if (out.status >= 400) console.error(`[auth/logout] Keycloak revoke answered HTTP ${out.status} (${errorName(out.json)}).`);
    } catch {
      console.error('[auth/logout] Keycloak revoke endpoint unreachable.');
    }
    res.status(204).end();
  }));

  return router;
}
