// Timeouts and Gemini pacing from the environment, their validation, and the layering check
// (runner < API < extension). Run: npm test
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  RUNTIME_KNOBS, parseRuntimeConfig, validateRuntimeConfig, runtimeConfig, resetRuntimeConfigForTests,
  describeRuntimeConfig, layeringWarnings, checkRunnerLayering,
} from '../src/config/runtime.js';
import { perMinuteLimit, GEMINI_TIMEOUT_MS } from '../src/services/gemini.js';
import { AGENT_CAPS, DEFAULT_TOOL_TIMEOUTS } from '../src/services/agent/agentService.js';

const NAMES = Object.keys(RUNTIME_KNOBS);

test('unset: every default equals the value that applied before these variables existed', () => {
  const { values, errors } = parseRuntimeConfig({});
  assert.deepEqual(errors, []);
  assert.deepEqual(values, {
    EXTRACT_TIMEOUT_MS: 8_000, ANALYZE_TIMEOUT_MS: 25_000, AGENT_TIMEOUT_MS: 120_000, GEMINI_TIMEOUT_MS: 30_000,
    GEMINI_RPM_FLASH_LITE: 15, GEMINI_RPM_OTHER: 5,
  });
  // …and the constants the code used before still agree with them.
  assert.equal(values.AGENT_TIMEOUT_MS, AGENT_CAPS.wallClockMs);
  assert.equal(values.GEMINI_TIMEOUT_MS, GEMINI_TIMEOUT_MS);
  assert.deepEqual(DEFAULT_TOOL_TIMEOUTS, { extractMs: 8_000, analyzeMs: 25_000, geminiMs: 30_000 });
});

test('empty strings count as unset', () => {
  const env = Object.fromEntries(NAMES.map((n) => [n, '  ']));
  assert.deepEqual(parseRuntimeConfig(env).errors, []);
});

test('valid values are used', () => {
  const { values, errors } = parseRuntimeConfig({
    EXTRACT_TIMEOUT_MS: '12000', ANALYZE_TIMEOUT_MS: ' 60000 ', AGENT_TIMEOUT_MS: '300000', GEMINI_TIMEOUT_MS: '45000',
    GEMINI_RPM_FLASH_LITE: '30', GEMINI_RPM_OTHER: '10',
  });
  assert.deepEqual(errors, []);
  assert.equal(values.EXTRACT_TIMEOUT_MS, 12_000);
  assert.equal(values.ANALYZE_TIMEOUT_MS, 60_000);
  assert.equal(values.AGENT_TIMEOUT_MS, 300_000);
  assert.equal(values.GEMINI_RPM_OTHER, 10);
});

test('invalid values are reported by name (and keep the default)', () => {
  for (const bad of ['0', '-5', '1.5', '1e4', 'abc', '999999999', '10ms']) {
    const { values, errors } = parseRuntimeConfig({ EXTRACT_TIMEOUT_MS: bad });
    assert.equal(errors.length, 1, `"${bad}" must be rejected`);
    assert.match(errors[0], /^EXTRACT_TIMEOUT_MS must be a whole number from 1000 to 120000/);
    assert.equal(values.EXTRACT_TIMEOUT_MS, 8_000);
  }
  assert.equal(parseRuntimeConfig({ GEMINI_RPM_OTHER: '0' }).errors.length, 1);
  assert.equal(parseRuntimeConfig({ AGENT_TIMEOUT_MS: '5000' }).errors.length, 1, 'below the 10 s minimum');
});

test('validateRuntimeConfig throws at boot on an invalid value, listing each one', () => {
  assert.throws(() => validateRuntimeConfig({ ANALYZE_TIMEOUT_MS: 'x', GEMINI_RPM_OTHER: '-1' }),
    /Invalid environment: ANALYZE_TIMEOUT_MS .*; GEMINI_RPM_OTHER /);
});

test('runtimeConfig reads process.env once; the start-up line has numbers only', () => {
  const saved = process.env.ANALYZE_TIMEOUT_MS;
  try {
    process.env.ANALYZE_TIMEOUT_MS = '40000';
    resetRuntimeConfigForTests();
    assert.equal(runtimeConfig().analyzeTimeoutMs, 40_000);
    process.env.ANALYZE_TIMEOUT_MS = '50000';
    assert.equal(runtimeConfig().analyzeTimeoutMs, 40_000, 'cached');
    assert.equal(describeRuntimeConfig(),
      '[config] Timeouts: extract 8000 ms, analyze 40000 ms, agent 120000 ms, gemini 30000 ms; Gemini pacing: flash-lite 15/min, other 5/min');
  } finally {
    if (saved === undefined) delete process.env.ANALYZE_TIMEOUT_MS; else process.env.ANALYZE_TIMEOUT_MS = saved;
    resetRuntimeConfigForTests();
  }
});

test('Gemini pacing: defaults 15 / 5, overridable', () => {
  assert.equal(perMinuteLimit('gemini-3.5-flash-lite'), 15);
  assert.equal(perMinuteLimit('gemini-3.8-flash'), 5);
  const cfg = { geminiRpmFlashLite: 60, geminiRpmOther: 20 };
  assert.equal(perMinuteLimit('gemini-3.5-flash-lite', cfg), 60);
  assert.equal(perMinuteLimit('gemini-3.8-pro', cfg), 20);
});

const DEFAULTS = { extractTimeoutMs: 8_000, analyzeTimeoutMs: 25_000 };
const RUNNER = { execTimeoutS: 5, analyzeTimeoutS: 20, threads: 1 };

test('layering: the defaults are above the runner defaults (no warning)', () => {
  assert.deepEqual(layeringWarnings(DEFAULTS, RUNNER), []);
});

test('layering: a Node timeout not above the runner one warns, naming both', () => {
  const warnings = layeringWarnings({ extractTimeoutMs: 5_000, analyzeTimeoutMs: 15_000 }, RUNNER);
  assert.equal(warnings.length, 2);
  assert.match(warnings[0], /WARNING: EXTRACT_TIMEOUT_MS \(5000 ms\) is not longer than the runner's EXEC_TIMEOUT \(5 s\)/);
  assert.match(warnings[1], /WARNING: ANALYZE_TIMEOUT_MS \(15000 ms\) is not longer than the runner's ANALYZE_TIMEOUT \(20 s\)/);
});

test('layering: an older runner without limits → one note with the pairing', () => {
  const [note] = layeringWarnings(DEFAULTS, undefined);
  assert.match(note, /Could not read the runner's timeouts/);
  assert.match(note, /EXEC_TIMEOUT \(default 5 s\)/);
});

test('checkRunnerLayering fetches the runner /health and logs the warnings', async () => {
  const lines = [];
  const log = { warn: (l) => lines.push(l) };
  const fetchOk = async (url) => {
    assert.equal(url, 'http://runner.test/health');
    return { ok: true, json: async () => ({ status: 'ok', limits: { execTimeoutS: 10, analyzeTimeoutS: 20 } }) };
  };
  const warnings = await checkRunnerLayering({ runnerUrl: 'http://runner.test', fetchImpl: fetchOk, log, cfg: DEFAULTS });
  assert.equal(warnings.length, 1);
  assert.deepEqual(lines, warnings);
  assert.match(lines[0], /EXTRACT_TIMEOUT_MS \(8000 ms\) is not longer than the runner's EXEC_TIMEOUT \(10 s\)/);

  lines.length = 0;
  const fetchDown = async () => { throw new TypeError('fetch failed'); };
  await checkRunnerLayering({ runnerUrl: 'http://runner.test', fetchImpl: fetchDown, log, cfg: DEFAULTS });
  assert.equal(lines.length, 1);
  assert.match(lines[0], /Could not read the runner's timeouts/);
});
