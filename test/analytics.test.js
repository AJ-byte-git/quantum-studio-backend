// V2-T (spec T3): POST /api/analytics is authenticated-only. The real keycloak-connect middleware runs in
// bearer-only mode (src/config/keycloak.js) against a fake Keycloak that serves a JWKS for a key made here, so a
// token signed with it is accepted and anything else is not. The database and the user upsert are replaced by
// recorders, so the test also proves that a rejected request never writes an event.
// Run: npm test   (node --test test/*.test.js)
import { test, before, after, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { generateKeyPairSync, createSign } from 'node:crypto';
import { register } from 'node:module';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

// Fakes for the database and the user upsert (no Postgres needed).
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(specifier, context, next) {
  if (specifier.endsWith('/config/db.js')) {
    return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent(
      'export default function db(table) {' +
      '  return { insert(row) { globalThis.__analyticsInserts.push({ table, row });' +
      '    return { returning: async () => [{ id: 1, event_type: row.event_type, created_at: "now" }] }; } };' +
      '}') };
  }
  if (specifier.endsWith('/services/UserService.js')) {
    return { shortCircuit: true, url: 'data:text/javascript,' + encodeURIComponent(
      'export default { async upsertUser(content) { globalThis.__analyticsUpserts.push(content.sub); return { id: 42 }; } };') };
  }
  return next(specifier, context);
}`));

globalThis.__analyticsInserts = [];
globalThis.__analyticsUpserts = [];

const REALM = 'test';
const CLIENT_ID = 'quantum-studio-backend';
const KID = 'test-key-1';
const { privateKey, publicKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const { privateKey: otherKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });

let kcServer, kcBase, appServer, base;

const b64url = (obj) => Buffer.from(JSON.stringify(obj)).toString('base64url');
function makeToken({ key = privateKey, typ = 'Bearer', expIn = 300, iss } = {}) {
  const now = Math.floor(Date.now() / 1000);
  const header = b64url({ alg: 'RS256', typ: 'JWT', kid: KID });
  const payload = b64url({
    typ, iss: iss ?? `${kcBase}/realms/${REALM}`, azp: CLIENT_ID, aud: 'account',
    iat: now - 5, exp: now + expIn, sub: 'user-sub-1', email: 'learner@example.test', preferred_username: 'learner',
  });
  const signer = createSign('RSA-SHA256');
  signer.update(`${header}.${payload}`);
  return `${header}.${payload}.${signer.sign(key).toString('base64url')}`;
}

before(async () => {
  // Fake Keycloak: only the JWKS endpoint keycloak-connect fetches to check a token's signature.
  const jwk = { ...publicKey.export({ format: 'jwk' }), kid: KID, alg: 'RS256', use: 'sig' };
  kcServer = http.createServer((req, res) => {
    if (req.url === `/realms/${REALM}/protocol/openid-connect/certs`) {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({ keys: [jwk] }));
    }
    res.writeHead(404).end();
  });
  await new Promise((resolve) => kcServer.listen(0, '127.0.0.1', resolve));
  kcBase = `http://127.0.0.1:${kcServer.address().port}`;

  Object.assign(process.env, {
    KEYCLOAK_URL: kcBase, KEYCLOAK_REALM: REALM, KEYCLOAK_CLIENT_ID: CLIENT_ID,
    KEYCLOAK_CLIENT_SECRET: 'test-only-not-a-secret', SESSION_SECRET: 'test-only-session-secret',
  });
  const root = path.resolve(import.meta.dirname, '..');
  const imp = (p) => import(pathToFileURL(path.join(root, p)));
  const { default: express } = await import('express');
  const { default: session } = await import('express-session');
  const { keycloak } = await imp('src/config/keycloak.js');
  const { default: analyticsRouter } = await imp('src/routes/analytics.js');
  const { errorHandler } = await imp('src/middleware/errorHandler.js');

  // The same middleware order as src/index.js (with an in-memory session store instead of Redis).
  const app = express();
  app.use(express.json());
  app.use(session({ secret: 'test-only-session-secret', resave: false, saveUninitialized: false }));
  app.use(keycloak.middleware({ logout: '/api/auth/logout', admin: '/' }));
  app.use('/api/analytics', analyticsRouter);
  app.use(errorHandler);
  appServer = app.listen(0, '127.0.0.1');
  await new Promise((resolve) => appServer.once('listening', resolve));
  base = `http://127.0.0.1:${appServer.address().port}/api/analytics`;
});

after(() => {
  appServer?.close();
  kcServer?.close();
});

beforeEach(() => {
  globalThis.__analyticsInserts.length = 0;
  globalThis.__analyticsUpserts.length = 0;
});

const post = (url, { token, cookie, body = { event_type: 'lesson_opened' } } = {}) => fetch(url, {
  method: 'POST',
  redirect: 'manual',
  headers: {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(cookie ? { Cookie: cookie } : {}),
  },
  body: JSON.stringify(body),
});

function assertRejected(res, what) {
  assert.ok(res.status === 401 || res.status === 403, `${what}: expected 401/403, got ${res.status}`);
  assert.equal(globalThis.__analyticsInserts.length, 0, `${what}: no event may be written`);
}

test('an unauthenticated POST is rejected and writes nothing', async () => {
  const res = await post(base);
  assertRejected(res, 'no token');
});

test('a forged, expired, wrong-issuer or wrong-type token is rejected', async () => {
  assertRejected(await post(base, { token: makeToken({ key: otherKey }) }), 'signed with another key');
  assertRejected(await post(base, { token: makeToken({ expIn: -60 }) }), 'expired');
  assertRejected(await post(base, { token: makeToken({ iss: 'http://evil.example/realms/test' }) }), 'wrong issuer');
  assertRejected(await post(base, { token: makeToken({ typ: 'Refresh' }) }), 'refresh token');
  assertRejected(await post(base, { token: 'not-a-jwt' }), 'garbage');
});

test('the old checkSso "login_required" round trip cannot get an anonymous event in', async () => {
  // With keycloak.checkSso() (before V2-T), this first request set a session flag and redirected, and a second
  // request carrying that session cookie went through with no user.
  const first = await post(`${base}?error=login_required`);
  assertRejected(first, 'error=login_required');
  const cookie = first.headers.get('set-cookie')?.split(';')[0];
  const second = await post(base, { cookie });
  assertRejected(second, 'follow-up with the session cookie');
  assert.equal(globalThis.__analyticsUpserts.length, 0);
});

test('an authenticated POST stores the event under the signed-in user', async () => {
  const res = await post(base, { token: makeToken(), body: { event_type: 'lesson_opened', event_metadata: { id: 'qubit' } } });
  assert.equal(res.status, 201);
  assert.deepEqual(globalThis.__analyticsUpserts, ['user-sub-1']);
  assert.equal(globalThis.__analyticsInserts.length, 1);
  const { table, row } = globalThis.__analyticsInserts[0];
  assert.equal(table, 'analytics_events');
  assert.equal(row.user_id, 42);
  assert.equal(row.event_type, 'lesson_opened');
});

test('an authenticated POST without event_type is a 400 and writes nothing', async () => {
  const res = await post(base, { token: makeToken(), body: {} });
  assert.equal(res.status, 400);
  assert.equal(globalThis.__analyticsInserts.length, 0);
});
