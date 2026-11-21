// /api/circuit analysis routes (V2-F4, V2-F6, V2-F5): `parameterValues` on every op, /observable, /sweep and /equivalence
// validation and payloads, the runner's UNBOUND_PARAMETERS body passing through, and the `target` (fake IBM device)
// on /simulate, /noise and /optimize plus GET /devices. Run with `npm test` (Node 20+).
//
// The real router, rate limiter, runner client and error handler run; `protect` (Keycloak) is replaced by a
// pass-through, and the qiskit-runner by a small local HTTP server that records what it receives.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import { register } from 'node:module';
import { pathToFileURL } from 'node:url';
import path from 'node:path';

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(specifier, context, next) {
  if (specifier.endsWith('/middleware/auth.js')) {
    return { url: 'data:text/javascript,export const protect = (req, res, next) => next();', shortCircuit: true };
  }
  return next(specifier, context);
}`));

const received = [];
let runnerReply = { status: 200, body: { success: true, circuit: 'qc', result: {}, meta: {} } };
const runner = http.createServer((req, res) => {
  let raw = '';
  req.on('data', (c) => { raw += c; });
  req.on('end', () => {
    received.push({ path: req.url, method: req.method, body: raw ? JSON.parse(raw) : undefined });
    res.writeHead(runnerReply.status, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(runnerReply.body));
  });
});

let server;
let base;

before(async () => {
  await new Promise((resolve) => runner.listen(0, '127.0.0.1', resolve));
  process.env.QISKIT_RUNNER_URL = `http://127.0.0.1:${runner.address().port}`;
  const { default: express } = await import('express');
  const root = path.resolve(import.meta.dirname, '..');
  const { default: router } = await import(pathToFileURL(path.join(root, 'src/routes/circuit.js')));
  const { errorHandler } = await import(pathToFileURL(path.join(root, 'src/middleware/errorHandler.js')));
  const app = express();
  app.set('trust proxy', true);   // the tests give each request its own client IP, so the 30/min bucket never trips
  app.use('/api/circuit', express.json({ limit: '1mb' }));
  app.use('/api/circuit', router);
  app.use(errorHandler);
  server = app.listen(0, '127.0.0.1');
  await new Promise((resolve) => server.once('listening', resolve));
  base = `http://127.0.0.1:${server.address().port}/api/circuit`;
});

after(() => {
  server.close();
  runner.close();
});

let client = 0;

async function post(route, body, ip) {
  received.length = 0;
  const res = await fetch(base + route, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Forwarded-For': ip ?? `10.1.${Math.floor(client / 250)}.${(client++ % 250) + 1}`,
    },
    body: JSON.stringify(body),
  });
  return { status: res.status, body: await res.json() };
}

async function get(route, ip) {
  received.length = 0;
  const res = await fetch(base + route, {
    headers: { 'X-Forwarded-For': ip ?? `10.2.${Math.floor(client / 250)}.${(client++ % 250) + 1}` },
  });
  return { status: res.status, body: await res.json(), headers: res.headers };
}

const CODE = 'from qiskit import QuantumCircuit\nqc = QuantumCircuit(1)\n';

test('every analysis route forwards parameterValues to the runner', async () => {
  const parameterValues = { 'θ': 0.5, 'v[0]': -1 };
  const cases = [
    ['/simulate', { shots: 10 }], ['/statevector', {}], ['/noise', { model: 'readout', p: 0.1 }],
    ['/optimize', {}], ['/inspect', {}], ['/observable', { observable: 'Z0' }],
    ['/equivalence', { circuitA: 'a', circuitB: 'b' }],
    ['/sweep', { observable: 'Z0', parameter: 'θ', start: 0, stop: 1, points: 3 }],
  ];
  for (const [route, extra] of cases) {
    const r = await post(route, { code: CODE, circuit: 'qc', ...extra, parameterValues });
    assert.equal(r.status, 200, `${route}: ${JSON.stringify(r.body)}`);
    assert.equal(received[0].path, route);
    assert.deepEqual(received[0].body.parameterValues, parameterValues, route);
  }
});

test('no parameterValues are added when the client sends none', async () => {
  await post('/simulate', { code: CODE, circuit: 'qc' });
  assert.equal('parameterValues' in received[0].body, false);
});

test('/observable and /sweep send exactly the validated fields to the runner', async () => {
  await post('/observable', { code: CODE, circuit: 'qc', observable: '0.5*X0 - Z0', extra: 'dropped' });
  assert.deepEqual(received[0].body, { code: CODE, circuit: 'qc', observable: '0.5*X0 - Z0' });
  await post('/sweep', { code: CODE, circuit: 'qc', observable: 'Z0', parameter: 'θ', start: -3, stop: 3, points: 50, extra: 1 });
  assert.deepEqual(received[0].body, { code: CODE, circuit: 'qc', observable: 'Z0', parameter: 'θ', start: -3, stop: 3, points: 50 });
});

test('validation: bad bodies are 400 VALIDATION_ERROR and never reach the runner', async () => {
  const sweep = { code: CODE, circuit: 'qc', observable: 'Z0', parameter: 'θ', start: 0, stop: 1, points: 5 };
  const cases = [
    ['/observable', { code: CODE, circuit: 'qc' }],
    ['/observable', { code: CODE, circuit: 'qc', observable: '   ' }],
    ['/observable', { code: CODE, circuit: 'qc', observable: 5 }],
    ['/observable', { code: CODE, circuit: 'qc', observable: 'Z'.repeat(1001) }],
    ['/observable', { code: CODE, circuit: 'qc', observable: 'Z0', parameterValues: { a: 'x' } }],
    ['/observable', { code: CODE, circuit: 'qc', observable: 'Z0', parameterValues: [1] }],
    ['/observable', { code: CODE, circuit: 'qc', observable: 'Z0', parameterValues: { '': 1 } }],
    ['/observable', { code: CODE, circuit: 'qc', observable: 'Z0', parameterValues: { a: null } }],
    ['/simulate', { code: CODE, circuit: 'qc', parameterValues: 3 }],
    ['/optimize', { code: CODE, circuit: 'qc', parameterValues: { a: '1' } }],
    ['/sweep', { ...sweep, points: 1 }], ['/sweep', { ...sweep, points: 51 }], ['/sweep', { ...sweep, points: 2.5 }],
    ['/sweep', { ...sweep, points: undefined }], ['/sweep', { ...sweep, stop: 0 }],
    ['/sweep', { ...sweep, start: '0' }], ['/sweep', { ...sweep, parameter: '' }], ['/sweep', { ...sweep, parameter: 7 }],
    ['/sweep', { ...sweep, observable: undefined }],
  ];
  for (const [route, body] of cases) {
    const r = await post(route, body);
    assert.equal(r.status, 400, `${route} ${JSON.stringify(body).slice(0, 90)} → ${r.status}`);
    assert.equal(r.body.code, 'VALIDATION_ERROR');
    assert.equal(received.length, 0, 'the runner was not called');
  }
});

test('limits: 1,000 characters and 2–50 points are accepted', async () => {
  assert.equal((await post('/observable', { code: CODE, circuit: 'qc', observable: 'Z'.repeat(1000) })).status, 200);
  for (const points of [2, 50]) {
    const r = await post('/sweep', { code: CODE, circuit: 'qc', observable: 'Z0', parameter: 'a', start: 1, stop: 0, points });
    assert.equal(r.status, 200, `points ${points}`);
  }
});

test('the runner\'s UNBOUND_PARAMETERS error passes through with its names', async () => {
  runnerReply = { status: 422, body: { success: false, code: 'UNBOUND_PARAMETERS', error: 'This circuit has unbound parameters: b', parameters: ['b'] } };
  const r = await post('/sweep', { code: CODE, circuit: 'qc', observable: 'Z0', parameter: 'a', start: 0, stop: 1, points: 3 });
  assert.equal(r.status, 422);
  assert.deepEqual(r.body, { status: 'fail', error: 'This circuit has unbound parameters: b', code: 'UNBOUND_PARAMETERS', parameters: ['b'] });
});

test('the runner\'s 422 VALIDATION_ERROR (mid-circuit measurement) keeps its status and message', async () => {
  runnerReply = { status: 422, body: { success: false, code: 'VALIDATION_ERROR', error: 'Observable needs a circuit without mid-circuit measurement (line 4).' } };
  const r = await post('/observable', { code: CODE, circuit: 'qc', observable: 'Z0' });
  assert.equal(r.status, 422);
  assert.equal(r.body.code, 'VALIDATION_ERROR');
  assert.match(r.body.error, /mid-circuit measurement \(line 4\)/);
  runnerReply = { status: 200, body: { success: true, circuit: 'qc', result: {}, meta: {} } };
});

test('rate limits: /inspect and /observable have their own 120/min bucket; the other routes share 30/min', async () => {
  const ip = '10.9.9.9';
  const body = { code: CODE, circuit: 'qc' };
  const obs = { ...body, observable: 'Z0' };
  const status = async (route, b) => (await post(route, b, ip)).status;

  // The on-demand routes (simulate, statevector, noise, optimize, sweep) share 30 per minute.
  const sweep = { ...obs, parameter: 'a', start: 0, stop: 1, points: 2 };
  for (let i = 0; i < 15; i++) assert.equal(await status('/simulate', body), 200);
  for (let i = 0; i < 15; i++) assert.equal(await status('/sweep', sweep), 200);
  assert.equal(await status('/statevector', body), 429, 'the 31st on-demand request');
  assert.equal(await status('/optimize', body), 429);

  // ... and that bucket being empty does not touch the interactive one.
  for (let i = 0; i < 60; i++) assert.equal(await status('/observable', obs), 200);
  for (let i = 0; i < 60; i++) assert.equal(await status('/inspect', body), 200);
  assert.equal(await status('/observable', obs), 429, 'the 121st interactive request');
  assert.equal(await status('/inspect', body), 429, '/inspect and /observable share their bucket');

  // Buckets are per user: another client is unaffected.
  assert.equal((await post('/observable', obs, '10.9.9.10')).status, 200);
  assert.equal((await post('/simulate', body, '10.9.9.10')).status, 200);
});

test('/equivalence sends exactly the validated fields (circuitA, circuitB, parameterValues) to the runner', async () => {
  await post('/equivalence', { code: CODE, circuitA: 'a', circuitB: 'b', circuit: 'ignored', extra: 1, parameterValues: { t: 0.5 } });
  assert.equal(received[0].path, '/equivalence');
  assert.deepEqual(received[0].body, { code: CODE, circuitA: 'a', circuitB: 'b', parameterValues: { t: 0.5 } });
  await post('/equivalence', { code: CODE, circuitA: 'a', circuitB: 'a' });
  assert.deepEqual(received[0].body, { code: CODE, circuitA: 'a', circuitB: 'a' }, 'the same circuit twice is allowed');
});

test('/equivalence validation: bad bodies are 400 VALIDATION_ERROR and never reach the runner', async () => {
  const ok = { code: CODE, circuitA: 'a', circuitB: 'b' };
  const cases = [
    { ...ok, circuitA: undefined }, { ...ok, circuitB: undefined }, { ...ok, circuitA: 'a b' }, { ...ok, circuitB: '1x' },
    { ...ok, circuitA: 5 }, { ...ok, circuitB: '' }, { code: CODE, circuit: 'a' }, { ...ok, code: '' },
    { ...ok, parameterValues: { t: 'x' } }, { ...ok, parameterValues: [1] },
  ];
  for (const body of cases) {
    const r = await post('/equivalence', body);
    assert.equal(r.status, 400, JSON.stringify(body).slice(0, 90));
    assert.equal(r.body.code, 'VALIDATION_ERROR');
    assert.equal(received.length, 0, 'the runner was not called');
  }
});

test('the runner\'s /equivalence result and errors (LIMIT_EXCEEDED, mid-circuit 422) pass through', async () => {
  const result = { equivalent: true, processFidelity: 1, numQubits: [2, 2], measurementsIgnored: false };
  runnerReply = { status: 200, body: { success: true, circuitA: 'a', circuitB: 'b', result, meta: {} } };
  let r = await post('/equivalence', { code: CODE, circuitA: 'a', circuitB: 'b' });
  assert.equal(r.status, 200);
  assert.deepEqual(r.body.result, result);
  assert.equal(r.body.circuitA, 'a');
  runnerReply = { status: 422, body: { success: false, code: 'LIMIT_EXCEEDED', error: 'Compare is limited to 10 qubits (circuit A has 11).' } };
  r = await post('/equivalence', { code: CODE, circuitA: 'a', circuitB: 'b' });
  assert.equal(r.status, 422);
  assert.equal(r.body.code, 'LIMIT_EXCEEDED');
  runnerReply = { status: 422, body: { success: false, code: 'UNBOUND_PARAMETERS', error: 'This circuit has unbound parameters: t, u', parameters: ['t', 'u'] } };
  r = await post('/equivalence', { code: CODE, circuitA: 'a', circuitB: 'b' });
  assert.deepEqual(r.body.parameters, ['t', 'u']);
  runnerReply = { status: 200, body: { success: true, circuit: 'qc', result: {}, meta: {} } };
});

test('rate limits: /equivalence is in the shared 30/min analysis bucket, not the interactive one', async () => {
  const ip = '10.8.8.8';
  const body = { code: CODE, circuitA: 'a', circuitB: 'b' };
  for (let i = 0; i < 30; i++) assert.equal((await post('/equivalence', body, ip)).status, 200);
  assert.equal((await post('/equivalence', body, ip)).status, 429, 'the 31st on-demand request');
  assert.equal((await post('/optimize', { code: CODE, circuit: 'qc' }, ip)).status, 429, 'shared with /optimize');
  assert.equal((await post('/observable', { code: CODE, circuit: 'qc', observable: 'Z0' }, ip)).status, 200, 'the interactive bucket is untouched');
});

// ── V2-F5: the Target switch ────────────────────────────────────────────────

const DEVICE = { type: 'device', name: 'fake_brisbane' };

test('target: { type: device } reaches the runner on /simulate, /optimize and the device noise model', async () => {
  let r = await post('/simulate', { code: CODE, circuit: 'qc', shots: 500, target: DEVICE });
  assert.equal(r.status, 200);
  assert.deepEqual(received[0].body, { code: CODE, circuit: 'qc', shots: 500, target: DEVICE });
  r = await post('/optimize', { code: CODE, circuit: 'qc', level: 3, target: DEVICE });
  assert.deepEqual(received[0].body, { code: CODE, circuit: 'qc', level: 3, target: DEVICE });
  r = await post('/noise', { code: CODE, circuit: 'qc', model: 'device', shots: 800, seed: 4, target: DEVICE });
  assert.equal(r.status, 200);
  assert.deepEqual(received[0].body, { code: CODE, circuit: 'qc', model: 'device', shots: 800, seed: 4, target: DEVICE });
  assert.equal('p' in received[0].body, false, 'the chip\'s errors are measured: no p');
});

test('target: absent, null and { type: ideal } send nothing extra (today\'s payloads)', async () => {
  for (const target of [undefined, null, { type: 'ideal' }, { type: 'ideal', name: 'ignored' }]) {
    await post('/simulate', { code: CODE, circuit: 'qc', shots: 10, target });
    assert.equal('target' in received[0].body, false, JSON.stringify(target));
    await post('/optimize', { code: CODE, circuit: 'qc', target });
    assert.equal('target' in received[0].body, false);
  }
});

test('target: the other noise models ignore it; they still need p', async () => {
  await post('/noise', { code: CODE, circuit: 'qc', model: 'depolarizing', p: 0.01, target: DEVICE });
  assert.deepEqual(received[0].body, { code: CODE, circuit: 'qc', model: 'depolarizing', p: 0.01, shots: 1000 });
  const r = await post('/noise', { code: CODE, circuit: 'qc', model: 'depolarizing', target: DEVICE });
  assert.equal(r.status, 400);
  assert.equal(received.length, 0);
});

test('target validation: bad shapes and a device model without a target are 400 and never reach the runner', async () => {
  const cases = [
    ['/simulate', { target: 'fake_manila' }], ['/simulate', { target: [] }], ['/simulate', { target: {} }],
    ['/simulate', { target: { type: 'real', name: 'ibm_brisbane' } }], ['/simulate', { target: { type: 'device' } }],
    ['/simulate', { target: { type: 'device', name: 7 } }], ['/simulate', { target: { type: 'device', name: '' } }],
    ['/simulate', { target: { type: 'device', name: '../etc/passwd' } }], ['/optimize', { target: { type: 'device', name: 'a b' } }],
    ['/optimize', { target: { type: 'device', name: 'x'.repeat(65) } }],
    ['/noise', { model: 'device', shots: 100 }], ['/noise', { model: 'device', target: { type: 'ideal' } }],
    ['/noise', { model: 'device', target: { type: 'device' } }],
  ];
  for (const [route, extra] of cases) {
    const r = await post(route, { code: CODE, circuit: 'qc', ...extra });
    assert.equal(r.status, 400, `${route} ${JSON.stringify(extra)}`);
    assert.equal(r.body.code, 'VALIDATION_ERROR');
    assert.equal(received.length, 0, `${route} ${JSON.stringify(extra)} reached the runner`);
  }
});

test('target: the runner\'s answers pass through (unknown device 400, LIMIT_EXCEEDED 422 with its plain reason)', async () => {
  runnerReply = { status: 400, body: { success: false, code: 'VALIDATION_ERROR', error: '`target.name` must be one of: fake_manila.' } };
  let r = await post('/simulate', { code: CODE, circuit: 'qc', target: { type: 'device', name: 'fake_nope' } });
  assert.equal(r.status, 400);
  assert.equal(r.body.code, 'VALIDATION_ERROR');
  const error = 'On fake_brisbane this circuit needs 18 qubits after routing; the device-noise limit is 14. Try fewer qubits or the Ideal simulator.';
  runnerReply = { status: 422, body: { success: false, code: 'LIMIT_EXCEEDED', error } };
  r = await post('/noise', { code: CODE, circuit: 'qc', model: 'device', target: DEVICE });
  assert.equal(r.status, 422);
  assert.equal(r.body.code, 'LIMIT_EXCEEDED');
  assert.equal(r.body.error, error);
  runnerReply = { status: 200, body: { success: true, circuit: 'qc', result: {}, meta: {} } };
});

test('GET /devices: a runner error is passed through and not cached', async () => {
  runnerReply = { status: 503, body: { success: false, code: 'RUNNER_BUSY', error: 'Runner busy, try again.' } };
  let r = await get('/devices');
  assert.equal(r.status, 503);
  assert.equal(r.body.code, 'RUNNER_BUSY');
  assert.equal(received[0].method, 'GET');
  runnerReply = { status: 200, body: { success: true, devices: [{ name: 'fake_manila', numQubits: 5 }], meta: {} } };
  r = await get('/devices');
  assert.equal(r.status, 200, 'an earlier failure must not be cached');
});

test('GET /devices: proxies the runner\'s list, with Cache-Control, and answers the next calls from its cache', async () => {
  runnerReply = { status: 200, body: { success: true, devices: [{ name: 'fake_manila', numQubits: 5 }, { name: 'fake_brisbane', numQubits: 127 }], meta: { ibmRuntime: 'x' } } };
  // the previous test cached the one-device list: the cache wins, so the runner is not asked again
  const r = await get('/devices');
  assert.equal(r.status, 200);
  assert.equal(r.body.success, true);
  assert.equal(r.body.devices.length, 1, 'served from the cache, not from the changed runner reply');
  assert.equal(received.length, 0, 'the runner was not called');
  assert.match(r.headers.get('cache-control'), /^private, max-age=3600$/);
});

test('GET /devices: 60 per minute per user, then 429 RATE_LIMITED', async () => {
  const ip = '10.9.9.9';
  let last;
  for (let i = 0; i < 60; i++) {
    last = await get('/devices', ip);
    assert.equal(last.status, 200, `request ${i + 1}`);
  }
  last = await get('/devices', ip);
  assert.equal(last.status, 429);
  assert.equal(last.body.code, 'RATE_LIMITED');
  assert.equal((await get('/devices', '10.9.9.10')).status, 200, 'another user has their own bucket');
});

test('GET /devices is not an analysis route: it uses neither the 30/min nor the interactive bucket', async () => {
  const ip = '10.7.7.7';
  for (let i = 0; i < 31; i++) await get('/devices', ip);
  assert.equal((await post('/simulate', { code: CODE, circuit: 'qc' }, ip)).status, 200);
});
