import { applyEdits, changedLines, describeLines } from './editing.js';

/**
 * The seven agent tools (V2-F7). Each executor gets the run context and the model's arguments and returns
 * `{ response, step? }`: `response` goes back to the model as the function response (data), `step` is the
 * one-line action/result shown in the run log (U2: our wording, never the model's text).
 *
 * Runner work goes through `ctx.runner(path, payload)`, which enforces the run's runner-call cap and the shared
 * rate-limit buckets, so agent code runs only in the same sandbox as the user's own code.
 *
 * Attempts: every successful `propose_edit` starts a new attempt (a snapshot of the working copy). Later tool
 * results attach to the current attempt; the best attempt is picked from them when the run is not verified (U3).
 */

export const CIRCUIT_NAME_RE = /^[A-Za-z_][A-Za-z0-9_]*$/;
export const MAX_AGENT_SHOTS = 2000;
const MAX_CODE_POINTS = 100_000;
const MAX_CIRCUITS_REPORTED = 8;
const MAX_DRAWING_CHARS = 1500;
const MAX_OUTCOMES_REPORTED = 32;

class ToolInputError extends Error {}

const pct = (p) => `${(100 * p).toFixed(1)} %`;

/** The attempt later tool results belong to: the last edit, or the baseline (the original file) before any edit. */
export function currentAttempt(run) {
  return run.attempts.length ? run.attempts[run.attempts.length - 1] : run.baseline;
}

function recordCheck(attempt, key, passed, summary) {
  attempt.checks.set(key, { passed, summary });
}

// ── extraction ──────────────────────────────────────────────────────────────

function summarizeCircuit(c) {
  const drawing = typeof c.textDraw === 'string' ? c.textDraw : '';
  return {
    name: c.name,
    qubits: c.num_qubits,
    clbits: c.numClbits,
    gates: c.num_gates,
    depth: c.depth,
    ops: c.ops,
    hasMeasurements: c.hasMeasurements,
    parameters: (c.parameters || []).map(p => p.name),
    diagnostics: (c.diagnostics || []).map(d => ({ rule: d.rule, severity: d.severity, message: d.message, line: d.line })),
    drawing: drawing.length > MAX_DRAWING_CHARS ? drawing.slice(0, MAX_DRAWING_CHARS) + '\n…(truncated)' : drawing,
  };
}

function diagnosticsSummary(circuits) {
  const all = circuits.flatMap(c => c.diagnostics || []);
  if (all.length === 0) return 'Diagnostics: none';
  const by = (s) => all.filter(d => d.severity === s).length;
  const parts = [];
  for (const [sev, word] of [['error', 'error'], ['warning', 'warning'], ['info', 'info']]) {
    const n = by(sev);
    if (n) parts.push(`${n} ${word}${n === 1 || word === 'info' ? '' : 's'}`);
  }
  return `Diagnostics: ${parts.join(', ')}`;
}

/** Runs /extract on the working copy, records it on the current attempt and returns the tool response. */
export async function runExtraction(ctx) {
  const { run } = ctx;
  const attempt = currentAttempt(run);
  try {
    const data = await ctx.runner('/extract', { code: run.working });
    const circuits = Array.isArray(data?.circuits) ? data.circuits : [];
    attempt.extraction = { ok: true, circuits: circuits.map(c => c.name) };
    run.lastExtraction = { text: run.working, circuits };
    const names = circuits.map(c => c.name);
    const shown = names.slice(0, 4).join(', ') + (names.length > 4 ? ', …' : '');
    return {
      response: {
        ok: true,
        circuits: circuits.slice(0, MAX_CIRCUITS_REPORTED).map(summarizeCircuit),
        ...(circuits.length > MAX_CIRCUITS_REPORTED ? { moreCircuits: circuits.length - MAX_CIRCUITS_REPORTED } : {}),
      },
      steps: [
        { kind: 'extract', ok: true, text: `Extracted ${circuits.length} circuit${circuits.length === 1 ? '' : 's'}${names.length ? ` (${shown})` : ''}` },
        { kind: 'diagnostics', ok: circuits.every(c => !(c.diagnostics || []).some(d => d.severity !== 'info')), text: diagnosticsSummary(circuits) },
      ],
    };
  } catch (err) {
    if (!err.toolVisible) throw err;
    attempt.extraction = { ok: false, error: err.message, code: err.code };
    run.lastExtraction = { text: run.working, circuits: [], error: err.message };
    return {
      response: { ok: false, code: err.code, error: err.message, ...(err.line ? { line: err.line } : {}) },
      steps: [{ kind: 'extract', ok: false, text: `Extraction failed: ${String(err.message).slice(0, 160)}` }],
    };
  }
}

// ── goal checks ─────────────────────────────────────────────────────────────

const normOutcome = (s) => String(s).replace(/\s+/g, '');

function parseExpected(list) {
  if (list === undefined || list === null) return null;
  if (!Array.isArray(list) || list.length === 0 || list.length > 256) throw new ToolInputError('expectedProbabilities must be a non-empty list of { outcome, probability }.');
  const out = new Map();
  let sum = 0;
  for (const e of list) {
    const outcome = normOutcome(e?.outcome ?? '');
    const p = Number(e?.probability);
    if (!/^[01]{1,64}$/.test(outcome) || !Number.isFinite(p) || p < 0 || p > 1) {
      throw new ToolInputError('Each expected outcome must be a bitstring of 0/1 with a probability from 0 to 1.');
    }
    out.set(outcome, (out.get(outcome) || 0) + p);
    sum += p;
  }
  if (Math.abs(sum - 1) > 0.02) throw new ToolInputError(`expectedProbabilities must add up to 1 (they add up to ${sum.toFixed(3)}).`);
  return out;
}

function parseTolerance(value, dflt) {
  if (value === undefined || value === null) return dflt;
  const t = Number(value);
  if (!Number.isFinite(t)) throw new ToolInputError('tolerance must be a number.');
  return Math.min(0.5, Math.max(0.001, t));
}

/** Total-variation distance between the measured and expected distributions (outcomes compared without spaces). */
export function totalVariation(actual, expected) {
  const a = new Map();
  for (const [k, p] of Object.entries(actual)) a.set(normOutcome(k), (a.get(normOutcome(k)) || 0) + p);
  const keys = new Set([...a.keys(), ...expected.keys()]);
  let d = 0;
  for (const k of keys) d += Math.abs((a.get(k) || 0) - (expected.get(k) || 0));
  return d / 2;
}

/** "000 49.8 % · 111 50.2 %": the 4 most likely outcomes, in bitstring order. */
function outcomesText(probs, prefix = '', suffix = '') {
  const top = Object.entries(probs).sort((x, y) => y[1] - x[1]).slice(0, 4).sort((x, y) => x[0].localeCompare(y[0]));
  const extra = Object.keys(probs).length > 4 ? ' · …' : '';
  return top.map(([k, p]) => `${prefix}${k}${suffix} ${pct(p)}`).join(' · ') + extra;
}

function parameterObject(list) {
  if (list === undefined || list === null) return undefined;
  if (!Array.isArray(list) || list.length > 1000) throw new ToolInputError('parameterValues must be a list of { name, value }.');
  const out = {};
  for (const e of list) {
    const name = typeof e?.name === 'string' ? e.name : '';
    const value = Number(e?.value);
    if (!name || [...name].length > 200 || !Number.isFinite(value)) throw new ToolInputError('Each parameter value needs a name and a finite number.');
    out[name] = value;
  }
  return out;
}

function circuitArg(args, field = 'circuit') {
  const name = args?.[field];
  if (typeof name !== 'string' || !CIRCUIT_NAME_RE.test(name)) throw new ToolInputError(`\`${field}\` must be a circuit variable name from extract_circuits.`);
  return name;
}

/** Tool-visible runner failure → the function response and a failed log step. */
function runnerFailure(err, label) {
  if (!err.toolVisible) throw err;
  return {
    response: { ok: false, code: err.code, error: err.message, ...(err.line ? { line: err.line } : {}), ...(err.parameters ? { parameters: err.parameters } : {}) },
    steps: [{ kind: label, ok: false, text: `${label === 'simulate' ? 'Simulation' : label === 'statevector' ? 'Statevector' : 'Equivalence check'} failed: ${String(err.message).slice(0, 160)}` }],
  };
}

// ── executors ───────────────────────────────────────────────────────────────

const executors = {
  async read_active_file(ctx) {
    const { run } = ctx;
    return {
      response: { fileName: run.fileName, lineCount: run.working.split('\n').length, text: run.working },
      steps: [{ kind: 'read', ok: true, text: 'Read the file' }],
    };
  },

  async propose_edit(ctx, args) {
    const { run } = ctx;
    if (run.usage.editAttempts >= run.caps.editAttempts) return ctx.capReached('edit');
    run.usage.editAttempts++;
    const result = applyEdits(run.working, args?.edits);
    if (!result.ok) {
      return {
        response: { ok: false, error: result.error, attemptsLeft: run.caps.editAttempts - run.usage.editAttempts },
        steps: [{ kind: 'edit', ok: false, text: 'Edit did not apply (the search text did not match); retrying' }],
      };
    }
    if (result.text === run.working) {
      return { response: { ok: false, error: 'The edit changes nothing.' }, steps: [{ kind: 'edit', ok: false, text: 'Edit changed nothing' }] };
    }
    const range = changedLines(run.working, result.text);
    run.working = result.text;
    run.attempts.push({ n: run.attempts.length + 1, text: result.text, range: changedLines(run.original, result.text), extraction: null, checks: new Map() });
    const editStep = { kind: 'edit', ok: true, text: describeLines(range) };
    // Extract right away: the model gets the result in the same turn (one model call saved per edit).
    if (run.usage.runnerCalls >= run.caps.runnerCalls) {
      return { response: { ok: true, extraction: 'skipped: the runner-call cap is reached' }, steps: [editStep] };
    }
    const extraction = await runExtraction(ctx);
    return { response: { ok: true, editedLines: range, extraction: extraction.response }, steps: [editStep, ...extraction.steps] };
  },

  async extract_circuits(ctx) {
    return runExtraction(ctx);
  },

  async simulate(ctx, args) {
    const { run } = ctx;
    const circuit = circuitArg(args);
    const shotsArg = args?.shots ?? 1000;
    const shots = Number.isInteger(shotsArg) ? Math.min(MAX_AGENT_SHOTS, Math.max(1, shotsArg)) : 1000;
    const expected = parseExpected(args?.expectedProbabilities);
    const tol = parseTolerance(args?.tolerance, 0.05);
    const parameterValues = parameterObject(args?.parameterValues);
    const attempt = currentAttempt(run);
    let data;
    try {
      data = await ctx.runner('/simulate', { code: run.working, circuit, shots, ...(parameterValues ? { parameterValues } : {}) });
    } catch (err) { return runnerFailure(err, 'simulate'); }
    const counts = data?.result?.counts || {};
    const total = Object.values(counts).reduce((s, n) => s + n, 0) || 1;
    const probs = Object.fromEntries(Object.entries(counts).map(([k, n]) => [k, n / total]));
    const response = {
      ok: true,
      circuit,
      shots: data?.result?.shots ?? shots,
      counts: Object.fromEntries(Object.entries(counts).sort((x, y) => y[1] - x[1]).slice(0, MAX_OUTCOMES_REPORTED)),
      ...(data?.result?.measurementsAdded ? { measurementsAdded: true } : {}),
    };
    let mark = '';
    if (expected) {
      const tvd = totalVariation(probs, expected);
      const passed = tvd <= tol;
      response.goalCheck = { matches: passed, totalVariationDistance: Number(tvd.toFixed(4)), tolerance: tol };
      recordCheck(attempt, `simulate:${circuit}`, passed, `simulate ${circuit}`);
      mark = passed ? ' ✓' : ' ✗';
    }
    return { response, steps: [{ kind: 'simulate', ok: expected ? response.goalCheck.matches : null, text: `Simulated ${circuit}: ${outcomesText(probs)}${mark}` }] };
  },

  async statevector(ctx, args) {
    const { run } = ctx;
    const circuit = circuitArg(args);
    const expected = parseExpected(args?.expectedProbabilities);
    const tol = parseTolerance(args?.tolerance, 0.01);
    const parameterValues = parameterObject(args?.parameterValues);
    const attempt = currentAttempt(run);
    let data;
    try {
      data = await ctx.runner('/statevector', { code: run.working, circuit, ...(parameterValues ? { parameterValues } : {}) });
    } catch (err) { return runnerFailure(err, 'statevector'); }
    const amps = Array.isArray(data?.result?.amplitudes) ? data.result.amplitudes : [];
    const probs = Object.fromEntries(amps.map(a => [a.basis, a.probability]));
    const response = {
      ok: true,
      circuit,
      numQubits: data?.result?.numQubits,
      amplitudes: amps.slice(0, MAX_OUTCOMES_REPORTED).map(a => ({ basis: a.basis, re: a.re, im: a.im, probability: a.probability })),
      ...(data?.result?.truncated ? { truncated: true } : {}),
      ...(data?.result?.measurementsRemoved ? { measurementsRemoved: true } : {}),
    };
    let mark = '';
    if (expected) {
      const tvd = totalVariation(probs, expected);
      const passed = tvd <= tol;
      response.goalCheck = { matches: passed, totalVariationDistance: Number(tvd.toFixed(4)), tolerance: tol };
      recordCheck(attempt, `statevector:${circuit}`, passed, `statevector ${circuit}`);
      mark = passed ? ' ✓' : ' ✗';
    }
    return {
      response,
      steps: [{ kind: 'statevector', ok: expected ? response.goalCheck.matches : null, text: `Statevector ${circuit}: ${outcomesText(probs, '|', '⟩')}${mark}` }],
    };
  },

  async get_diagnostics(ctx, args) {
    const { run } = ctx;
    const last = run.lastExtraction;
    if (!last || last.text !== run.working) {
      return { response: { ok: false, error: 'No extraction of the current working copy yet. Call extract_circuits first.' } };
    }
    const only = args?.circuit;
    const circuits = last.circuits.filter(c => !only || c.name === only);
    const diagnostics = circuits.flatMap(c => (c.diagnostics || []).map(d => ({ circuit: c.name, rule: d.rule, severity: d.severity, message: d.message, line: d.line })));
    return {
      response: { ok: true, diagnostics, ...(last.error ? { extractionError: last.error } : {}) },
      steps: [{ kind: 'diagnostics', ok: !diagnostics.some(d => d.severity !== 'info'), text: diagnosticsSummary(circuits) }],
    };
  },

  async check_equivalence(ctx, args) {
    const { run } = ctx;
    const a = circuitArg(args, 'circuitA');
    const withOriginal = args?.compareWithOriginal === true;
    const attempt = currentAttempt(run);
    let code;
    let circuitA;
    let circuitB;
    let label;
    if (withOriginal) {
      code = originalVsEditedCode(run.original, run.working, a);
      if ([...code].length > MAX_CODE_POINTS) {
        return { response: { ok: false, error: 'The file is too large to compare its original and edited versions (the combined code is over 100,000 characters).' } };
      }
      circuitA = `qs_original_${a}`;
      circuitB = `qs_edited_${a}`;
      label = 'the original';
    } else {
      code = run.working;
      circuitA = a;
      circuitB = circuitArg(args, 'circuitB');
      label = circuitB;
    }
    let data;
    try {
      data = await ctx.runner('/equivalence', { code, circuitA, circuitB });
    } catch (err) { return runnerFailure(err, 'equivalence'); }
    const r = data?.result || {};
    const passed = r.equivalent === true;
    recordCheck(attempt, `equivalence:${a}:${withOriginal ? '<original>' : circuitB}`, passed, `equivalence ${a}`);
    const text = withOriginal
      ? (passed ? `Equivalent to the original ✓` : `Not equivalent to the original ✗`)
      : (passed ? `${a} is equivalent to ${label} ✓` : `${a} is not equivalent to ${label} ✗`);
    return {
      response: {
        ok: true,
        equivalent: passed,
        processFidelity: r.processFidelity ?? null,
        numQubits: r.numQubits,
        measurementsIgnored: r.measurementsIgnored,
        ...(r.reason ? { reason: r.reason } : {}),
      },
      steps: [{ kind: 'equivalence', ok: passed, text: withOriginal ? `${a}: ${text}` : text }],
    };
  },
};

/**
 * One code text holding both versions for `check_equivalence` with `compareWithOriginal`: each version runs with
 * `exec` in its own namespace (so their variables cannot collide), and the two circuits are bound to
 * `qs_original_<name>` and `qs_edited_<name>`. The sources are embedded as JSON string literals, which are valid
 * Python string literals. It runs in the same runner sandbox as any user code. `name` is validated by the caller.
 */
export function originalVsEditedCode(original, edited, name) {
  const lit = (s) => JSON.stringify(s);
  return [
    '__qs_ns_original = {"__name__": "__main__"}',
    `exec(compile(${lit(original)}, "<original>", "exec"), __qs_ns_original)`,
    '__qs_ns_edited = {"__name__": "__main__"}',
    `exec(compile(${lit(edited)}, "<edited>", "exec"), __qs_ns_edited)`,
    `qs_original_${name} = __qs_ns_original.get("${name}")`,
    `qs_edited_${name} = __qs_ns_edited.get("${name}")`,
    'del __qs_ns_original, __qs_ns_edited',
    '',
  ].join('\n');
}

/**
 * Runs one tool call. Unknown names are refused (the tool set is closed); bad arguments come back to the model as
 * an error it can fix. Infrastructure errors (runner down, the run's own caps, cancellation) propagate.
 */
export async function executeTool(ctx, name, args) {
  const fn = Object.prototype.hasOwnProperty.call(executors, name) ? executors[name] : null;
  if (!fn) {
    return {
      response: { ok: false, error: `Unknown tool "${String(name).slice(0, 64)}". Only these tools exist: ${Object.keys(executors).join(', ')}.` },
      steps: [{ kind: 'info', ok: false, text: 'Refused a request for a tool that does not exist' }],
    };
  }
  try {
    return await fn(ctx, args && typeof args === 'object' ? args : {});
  } catch (err) {
    if (err instanceof ToolInputError) return { response: { ok: false, error: err.message } };
    throw err;
  }
}

export const TOOL_EXECUTOR_NAMES = Object.freeze(Object.keys(executors));
