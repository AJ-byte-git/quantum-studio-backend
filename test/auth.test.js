// V2-AUTH: sign-in token flow against a fake Keycloak and a fake Redis (no real login needed).
// Run: npm test   (node --test test/*.test.js)
import { test, before, after, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { createHash } from 'node:crypto';
import express from 'express';
import { createAuthFlowRouter, parseLoopbackRedirect } from '../src/routes/authFlow.js';
import { createAuthStore, STATE_TTL_SECONDS, CODE_TTL_SECONDS } from '../src/services/authStore.js';
import { createAuthLimiter } from '../src/middleware/rateLimit.js';
import { errorHandler } from '../src/middleware/errorHandler.js';

const ACCESS = 'SENTINEL-ACCESS-TOKEN-aaaaaaaaaaaa';
const REFRESH = 'SENTINEL-REFRESH-TOKEN-bbbbbbbbbbbb';
const NEW_REFRESH = 'SENTINEL-ROTATED-REFRESH-cccccccccc';
const CLIENT_SECRET = 'SENTINEL-CLIENT-SECRET-dddddddddd';

// ── captured logs (asserted token-free at the end) ──────────────────────────
const logged = [];
for (const level of ['log', 'error', 'warn', 'info']) {
  const original = console[level];
  console[level] = (...args) => { logged.push(args.map(String).join(' ')); if (process.env.TEST_VERBOSE) original(...args); };
}

// ── fake Redis with a clock ─────────────────────────────────────────────────
function fakeRedis() {
  const data = new Map();
  const redis = {
    now: 1_000_000,
    sets: [],
    async set(key, value, opts) { redis.sets.push({ key, ttl: opts.EX }); data.set(key, { value, expiresAt: redis.now + opts.EX * 1000 }); },
    async getDel(key) {
      const e = data.get(key);
      data.delete(key);
      return e && e.expiresAt > redis.now ? e.value : null;
    },
    keys: () => [...data.keys()],
  };
  return redis;
}

// ── fake Keycloak ───────────────────────────────────────────────────────────
const kc = { requests: [], respond: null, server: null, base: '' };
function startKeycloak() {
  kc.server = http.createServer((req, res) => {
    let raw = '';
    req.on('data', (c) => (raw += c));
    req.on('end', () => {
      const entry = { path: req.url, form: Object.fromEntries(new URLSearchParams(raw)) };
      kc.requests.push(entry);
      if (kc.respond === 'destroy') return req.socket.destroy();
      const { status, body } = kc.respond(entry);
      res.writeHead(status, { 'Content-Type': 'application/json' });
      res.end(body === undefined ? '' : JSON.stringify(body));
    });
  });
  return new Promise((resolve) => kc.server.listen(0, '127.0.0.1', () => {
    kc.base = `http://127.0.0.1:${kc.server.address().port}`;
    resolve();
  }));
}
const kcOk = () => ({ status: 200, body: { access_token: ACCESS, refresh_token: REFRESH, expires_in: 300, refresh_expires_in: 2592000 } });
const kcRequests = (suffix) => kc.requests.filter((r) => r.path.endsWith(suffix));

// ── app under test ──────────────────────────────────────────────────────────
let redis, app, base, appServer;
function buildApp(limiters = {}) {
  // Fresh, generous limiters per app: the module-level ones would carry counts from test to test.
  limiters = { flow: createAuthLimiter(1000), refresh: createAuthLimiter(1000), ...limiters };
  redis = fakeRedis();
  const router = createAuthFlowRouter({
    store: createAuthStore(redis),
    env: {
      KEYCLOAK_URL: kc.base, KEYCLOAK_REALM: 'test', KEYCLOAK_CLIENT_ID: 'code-learn-backend',
      KEYCLOAK_CLIENT_SECRET: CLIENT_SECRET, PORT: '3000',
    },
    limiters,
  });
  app = express();
  app.use('/api/auth', express.json({ limit: '16kb' }));
  app.use('/api/auth', router);
  app.use(errorHandler);
}
function listen() {
  return new Promise((resolve) => {
    appServer = app.listen(0, '127.0.0.1', () => { base = `http://127.0.0.1:${appServer.address().port}`; resolve(); });
  });
}
const close = (server) => new Promise((resolve) => { server.closeAllConnections?.(); server.close(resolve); });

before(startKeycloak);
after(async () => { if (appServer) await close(appServer); await close(kc.server); });
beforeEach(async () => {
  if (appServer) await close(appServer);
  buildApp();
  await listen();
  kc.requests = [];
  kc.respond = kcOk;
});

const REDIRECT = 'http://127.0.0.1:51234/callback/abcdef';
const NONCE = 'n0nce_n0nce_n0nce_1234';
const post = (path, body) => fetch(base + path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});
const get = (path) => fetch(base + path, { redirect: 'manual' });

/** Runs /login and returns { state, challenge, location } from the Keycloak redirect. */
async function login(redirect = REDIRECT, nonce = NONCE) {
  const res = await get(`/api/auth/login?redirect=${encodeURIComponent(redirect)}&nonce=${nonce}`);
  assert.equal(res.status, 302);
  const location = new URL(res.headers.get('location'));
  return { location, state: location.searchParams.get('state'), challenge: location.searchParams.get('code_challenge') };
}

// ── 1. redirect validation ──────────────────────────────────────────────────
test('parseLoopbackRedirect accepts only http loopback with an explicit port', () => {
  for (const ok of ['http://127.0.0.1:5000/cb', 'http://localhost:61000/callback/x', 'http://LOCALHOST:1234/']) {
    assert.ok(parseLoopbackRedirect(ok), ok);
  }
  for (const bad of [
    'https://evil.example', 'https://127.0.0.1:5000/cb', 'http://evil.com:80', 'http://evil.com:5000/cb',
    'javascript:alert(1)', 'http://127.0.0.1/cb', 'http://localhost/cb', 'http://localhost:80/cb',
    'http://127.0.0.1:5000@evil.com:80/', 'http://user:pw@127.0.0.1:5000/', 'http://127.0.0.1.evil.com:5000/', // ggignore: fake credential-in-URL inputs that must be rejected
    'http://localhost.evil.com:5000/', 'http://[::1]:5000/', 'data:text/html,x', 'file:///etc/passwd',
    '', 'not a url', undefined, null, 42, ['http://127.0.0.1:5000/'],
  ]) {
    assert.equal(parseLoopbackRedirect(bad), null, String(bad));
  }
  // A backslash trick resolves to the loopback host, never to evil.com.
  const tricky = parseLoopbackRedirect('http://127.0.0.1:5000\\@evil.com/');
  assert.equal(tricky?.hostname, '127.0.0.1');
});

test('/login: loopback redirect is accepted; everything else is 400', async () => {
  for (const bad of ['https://evil.example/x', 'http://evil.com:80/x', 'javascript:alert(1)', 'http://127.0.0.1/cb']) {
    const res = await get(`/api/auth/login?redirect=${encodeURIComponent(bad)}`);
    assert.equal(res.status, 400, bad);
    assert.equal((await res.json()).code, 'VALIDATION_ERROR');
  }
  assert.equal((await get('/api/auth/login')).status, 400);
  assert.equal((await get(`/api/auth/login?redirect=${encodeURIComponent(REDIRECT)}&nonce=short`)).status, 400);
  assert.equal(redis.keys().length, 0, 'nothing is stored for refused logins');

  const { location } = await login();
  assert.equal(location.origin + location.pathname, `${kc.base}/realms/test/protocol/openid-connect/auth`);
  assert.equal(location.searchParams.get('scope'), 'openid profile email offline_access');
  assert.equal(location.searchParams.get('response_type'), 'code');
  assert.equal(location.searchParams.get('code_challenge_method'), 'S256');
  assert.equal(location.searchParams.get('redirect_uri'), 'http://localhost:3000/api/auth/callback');
  assert.ok(!location.toString().includes('127.0.0.1%3A51234'), 'the extension URL is not sent to Keycloak');
});

// ── 2. state: random, single use, TTL ───────────────────────────────────────
test('state is >=128-bit random, stored for 10 minutes, and single use', async () => {
  const a = await login();
  const b = await login();
  assert.notEqual(a.state, b.state);
  assert.ok(Buffer.from(a.state, 'base64url').length >= 16);
  assert.deepEqual(redis.sets.filter((s) => s.key.startsWith('auth:state:')).map((s) => s.ttl), [STATE_TTL_SECONDS, STATE_TTL_SECONDS]);
  assert.equal(STATE_TTL_SECONDS, 600);

  const first = await get(`/api/auth/callback?code=kc-code&state=${a.state}`);
  assert.equal(first.status, 200);
  const replay = await get(`/api/auth/callback?code=kc-code&state=${a.state}`);
  assert.equal(replay.status, 400, 'a used state is refused');
  assert.equal(kcRequests('/token').length, 1, 'no second token exchange');

  assert.equal((await get('/api/auth/callback?code=x&state=does-not-exist-does-not-exist')).status, 400);
  assert.equal((await get('/api/auth/callback?code=x')).status, 400);
});

test('state expires after its TTL', async () => {
  const { state } = await login();
  redis.now += (STATE_TTL_SECONDS + 1) * 1000;
  const res = await get(`/api/auth/callback?code=kc-code&state=${state}`);
  assert.equal(res.status, 400);
  assert.equal(kcRequests('/token').length, 0);
});

// ── 3. callback: PKCE, no token in the URL ──────────────────────────────────
test('callback exchanges with the PKCE verifier and parks the tokens behind a one-time code', async () => {
  const { state, challenge } = await login();
  const res = await get(`/api/auth/callback?code=kc-code&state=${state}`);
  assert.equal(res.status, 200);
  const html = await res.text();
  assert.equal(res.headers.get('cache-control'), 'no-store');
  assert.equal(res.headers.get('referrer-policy'), 'no-referrer');

  const [tokenReq] = kcRequests('/token');
  assert.equal(tokenReq.form.grant_type, 'authorization_code');
  assert.equal(tokenReq.form.client_secret, CLIENT_SECRET);
  assert.equal(tokenReq.form.code, 'kc-code');
  assert.equal(createHash('sha256').update(tokenReq.form.code_verifier).digest('base64url'), challenge, 'verifier matches the challenge');

  assert.ok(!html.includes(ACCESS) && !html.includes(REFRESH), 'no token in the page');
  const target = html.match(/window\.location\.replace\(("[^"]+")\)/);
  assert.ok(target, 'page redirects to the extension');
  const url = new URL(JSON.parse(target[1]));
  assert.equal(url.origin + url.pathname, REDIRECT);
  assert.equal(url.searchParams.get('nonce'), NONCE);
  assert.ok(!url.searchParams.has('token'));
  const code = url.searchParams.get('code');
  assert.ok(code && !code.includes('SENTINEL'));
  assert.deepEqual(redis.sets.filter((s) => s.key.startsWith('auth:code:')).map((s) => s.ttl), [CODE_TTL_SECONDS]);
  assert.equal(CODE_TTL_SECONDS, 60);
});

test('callback with a Keycloak error or a failed exchange sends no tokens and tells the extension', async () => {
  let { state } = await login();
  let res = await get(`/api/auth/callback?error=access_denied&state=${state}`);
  assert.equal(res.status, 400);
  assert.match(await res.text(), /error=login_failed/);

  ({ state } = await login());
  kc.respond = () => ({ status: 400, body: { error: 'invalid_grant', error_description: `Code not valid ${REFRESH}` } });
  res = await get(`/api/auth/callback?code=bad&state=${state}`);
  assert.equal(res.status, 500);
  assert.ok(!(await res.text()).includes('code='), 'no code issued');

  ({ state } = await login());
  kc.respond = () => ({ status: 200, body: { access_token: ACCESS } });  // offline_access missing
  res = await get(`/api/auth/callback?code=c&state=${state}`);
  assert.equal(res.status, 500);
  assert.equal(redis.keys().filter((k) => k.startsWith('auth:code:')).length, 0);

  ({ state } = await login());
  kc.respond = 'destroy';
  res = await get(`/api/auth/callback?code=c&state=${state}`);
  assert.equal(res.status, 502);
});

// ── 4. exchange: once only ──────────────────────────────────────────────────
async function signInForCode() {
  const { state } = await login();
  const html = await (await get(`/api/auth/callback?code=kc-code&state=${state}`)).text();
  return new URL(JSON.parse(html.match(/window\.location\.replace\(("[^"]+")\)/)[1])).searchParams.get('code');
}

test('exchange returns the tokens once; the second call is INVALID_AUTH_CODE', async () => {
  const code = await signInForCode();
  const first = await post('/api/auth/exchange', { code });
  assert.equal(first.status, 200);
  assert.equal(first.headers.get('cache-control'), 'no-store');
  assert.deepEqual(await first.json(), { accessToken: ACCESS, refreshToken: REFRESH, expiresIn: 300, refreshExpiresIn: 2592000 });

  const second = await post('/api/auth/exchange', { code });
  assert.equal(second.status, 400);
  assert.deepEqual(await second.json(), { status: 'fail', error: 'This sign-in code is invalid or has expired.', code: 'INVALID_AUTH_CODE' });
});

test('exchange: concurrent calls yield the tokens exactly once; bad input and expiry are INVALID_AUTH_CODE', async () => {
  const code = await signInForCode();
  const results = await Promise.all(Array.from({ length: 5 }, () => post('/api/auth/exchange', { code })));
  assert.deepEqual(results.map((r) => r.status).sort(), [200, 400, 400, 400, 400]);

  for (const body of [{ code: 'nope' }, { code: 'x'.repeat(40) }, { code: 5 }, { code: ['a'] }]) {
    const res = await post('/api/auth/exchange', body);
    assert.equal(res.status, 400);
    assert.equal((await res.json()).code, 'INVALID_AUTH_CODE');
  }
  assert.equal((await post('/api/auth/exchange', 'not-an-object')).status, 400);

  const late = await signInForCode();
  redis.now += (CODE_TTL_SECONDS + 1) * 1000;
  const res = await post('/api/auth/exchange', { code: late });
  assert.equal((await res.json()).code, 'INVALID_AUTH_CODE');
});

// ── 5. refresh ──────────────────────────────────────────────────────────────
test('refresh: success, rotation, and the request Keycloak sees', async () => {
  const res = await post('/api/auth/refresh', { refreshToken: REFRESH });
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { accessToken: ACCESS, refreshToken: REFRESH, expiresIn: 300, refreshExpiresIn: 2592000 });
  const [req] = kcRequests('/token');
  assert.deepEqual(req.form, { grant_type: 'refresh_token', client_id: 'code-learn-backend', client_secret: CLIENT_SECRET, refresh_token: REFRESH });

  kc.respond = () => ({ status: 200, body: { access_token: ACCESS, refresh_token: NEW_REFRESH, expires_in: 300, refresh_expires_in: 100 } });
  assert.equal((await (await post('/api/auth/refresh', { refreshToken: REFRESH })).json()).refreshToken, NEW_REFRESH);

  kc.respond = () => ({ status: 200, body: { access_token: ACCESS, expires_in: 300 } });  // no refresh_token in the reply
  assert.equal((await (await post('/api/auth/refresh', { refreshToken: REFRESH })).json()).refreshToken, REFRESH);
});

test('refresh: invalid_grant -> 401 REFRESH_EXPIRED', async () => {
  kc.respond = () => ({ status: 400, body: { error: 'invalid_grant', error_description: 'Token is not active' } });
  const res = await post('/api/auth/refresh', { refreshToken: REFRESH });
  assert.equal(res.status, 401);
  const body = await res.json();
  assert.equal(body.code, 'REFRESH_EXPIRED');
  assert.equal(body.status, 'fail');
});

test('refresh: Keycloak down or misbehaving -> 502 AUTH_UNAVAILABLE', async () => {
  const cases = [
    'destroy',
    () => ({ status: 503, body: undefined }),
    () => ({ status: 500, body: { error: 'server_error' } }),
    () => ({ status: 401, body: { error: 'invalid_client' } }),     // our misconfiguration, not the user's fault
    () => ({ status: 400, body: { error: 'unauthorized_client' } }),
    () => ({ status: 200, body: { nothing: true } }),
  ];
  for (const respond of cases) {
    kc.respond = respond;
    const res = await post('/api/auth/refresh', { refreshToken: REFRESH });
    assert.equal(res.status, 502, String(respond));
    assert.equal((await res.json()).code, 'AUTH_UNAVAILABLE');
  }
});

test('refresh: validates its body and is rate limited per IP', async () => {
  for (const body of [{}, { refreshToken: 5 }, { refreshToken: '' }, { refreshToken: 'x'.repeat(9000) }, []]) {
    assert.equal((await post('/api/auth/refresh', body)).status, 400);
  }
  assert.equal(kc.requests.length, 0);

  await close(appServer);
  buildApp({ refresh: createAuthLimiter(3) });
  await listen();
  const statuses = [];
  for (let i = 0; i < 5; i++) statuses.push((await post('/api/auth/refresh', { refreshToken: REFRESH })).status);
  assert.deepEqual(statuses, [200, 200, 200, 429, 429]);
});

// ── 6. logout ───────────────────────────────────────────────────────────────
test('logout: 204, ends the session and revokes the token at Keycloak', async () => {
  kc.respond = () => ({ status: 204, body: undefined });
  const res = await post('/api/auth/logout', { refreshToken: REFRESH });
  assert.equal(res.status, 204);
  const [out] = kcRequests('/logout');
  assert.deepEqual(out.form, { client_id: 'code-learn-backend', client_secret: CLIENT_SECRET, refresh_token: REFRESH });
  const [revoke] = kcRequests('/revoke');
  assert.equal(revoke.form.token, REFRESH);
  assert.equal(revoke.form.token_type_hint, 'refresh_token');
});

test('logout: 204 even if Keycloak already forgot the token; 502 only when it is unreachable', async () => {
  kc.respond = () => ({ status: 400, body: { error: 'invalid_grant' } });
  assert.equal((await post('/api/auth/logout', { refreshToken: REFRESH })).status, 204);

  kc.respond = 'destroy';
  const res = await post('/api/auth/logout', { refreshToken: REFRESH });
  assert.equal(res.status, 502);
  assert.equal((await res.json()).code, 'AUTH_UNAVAILABLE');

  assert.equal((await post('/api/auth/logout', {})).status, 400);
});

// ── 7. nothing secret in logs or error bodies ───────────────────────────────
test('no token, code, client secret or verifier appears in any log line or error body', async () => {
  const bodies = [];
  const { state } = await login();
  const code = await signInForCode();
  const verifier = kcRequests('/token').at(-1).form.code_verifier;
  await post('/api/auth/exchange', { code });   // the legitimate use (its body holds the tokens by design); only replays are checked

  // Provoke every failure path with secrets in the request and in Keycloak's replies.
  kc.respond = () => ({ status: 400, body: { error: 'invalid_grant', error_description: `echo ${REFRESH} ${ACCESS} ${CLIENT_SECRET}` } });
  bodies.push(await (await post('/api/auth/refresh', { refreshToken: REFRESH })).text());
  kc.respond = () => ({ status: 500, body: { error: `x ${REFRESH}`, error_description: ACCESS } });
  bodies.push(await (await post('/api/auth/refresh', { refreshToken: REFRESH })).text());
  bodies.push(await (await post('/api/auth/logout', { refreshToken: REFRESH })).text());
  kc.respond = 'destroy';
  bodies.push(await (await post('/api/auth/refresh', { refreshToken: REFRESH })).text());
  bodies.push(await (await post('/api/auth/exchange', { code })).text());
  bodies.push(await (await post('/api/auth/exchange', { code: `${code}${REFRESH}` })).text());
  bodies.push(await (await post('/api/auth/refresh', '{"refreshToken": ' + REFRESH + ' broken')).text());
  bodies.push(await (await get(`/api/auth/callback?code=${REFRESH}&state=${state}`)).text());
  bodies.push(await (await get(`/api/auth/callback?code=${code}&state=${state}`)).text());

  const secrets = [ACCESS, REFRESH, NEW_REFRESH, CLIENT_SECRET, verifier, code, state];
  for (const secret of secrets) {
    for (const line of logged) assert.ok(!line.includes(secret), `log line leaks a secret: ${line.slice(0, 120)}`);
    for (const body of bodies) assert.ok(!body.includes(secret), `response body leaks a secret: ${body.slice(0, 120)}`);
  }
  assert.ok(logged.length > 0, 'errors were logged at all');
});
