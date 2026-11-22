import crypto from 'node:crypto';
import { AppError } from '../../middleware/errorHandler.js';
import {
  geminiFailure, redact, defaultModelFrom, RATE_LIMIT_MESSAGE, modelUnavailableMessage,
} from '../gemini.js';
import { TOOL_DECLARATIONS, systemInstruction, firstUserMessage, parseFinal, newBoundary } from './prompt.js';
import { executeTool, runExtraction, currentAttempt } from './tools.js';
import { describeLines } from './editing.js';

/**
 * Agent runs (V2-F7): a Gemini function-calling loop over the seven tools, with the caps of spec F7-2 and the
 * free-tier budget of the F7 prompt (1b).
 *
 * Run store: in memory, in this Node process. The backend is a single local process (spec §12.9 makes the same
 * choice for rate limits), a run holds live AbortControllers that cannot be serialised anyway, and a run is
 * worthless after a restart (its HTTP calls are gone). Finished runs are dropped 15 minutes after they end.
 *
 * Status: queued → running → succeeded | unverified | failed | cancelled.
 *   succeeded   the model said GOAL_MET and the tool results after the final edit support it (an error-free
 *               extraction of the final text, and no failed goal check on it)
 *   unverified  anything else that left at least one attempt that extracted without errors: the best one is the
 *               proposal (U3, "Goal not verified")
 *   failed      no usable attempt, or an error before any work (no key, retired model, runner down…)
 *   cancelled   DELETE /api/ai/agent/:runId
 */

export const AGENT_CAPS = Object.freeze({
  editAttempts: 5,
  runnerCalls: 10,
  wallClockMs: 120_000,
  modelCalls: 12,
  toolCallsPerTurn: 8,
});
export const RUN_TTL_MS = 15 * 60 * 1000;
/** Per-call limits inside a run (each is also cut to the run's remaining time). ai.js passes the env values (V2-T). */
export const DEFAULT_TOOL_TIMEOUTS = Object.freeze({ extractMs: 8_000, analyzeMs: 25_000, geminiMs: 30_000 });
const TERMINAL = new Set(['succeeded', 'unverified', 'failed', 'cancelled']);
const MAX_STEPS = 80;

/** Errors from the runner that the model should see and can react to (its code raised, a cap, a busy slot…). */
function isToolVisible(err) {
  if (!(err instanceof AppError)) return false;
  if (err.code === 'RATE_LIMITED' || err.code === 'RUNNER_UNAVAILABLE' || err.code === 'CLIENT_CLOSED') return false;
  return (err.status >= 400 && err.status < 500) || err.code === 'RUNNER_BUSY' || err.code === 'RUNNER_TIMEOUT';
}

class StopRun extends Error {
  constructor(reason, { status, code } = {}) { super(reason); this.reason = reason; this.forceStatus = status; this.stopCode = code; }
}

const sha256 = (s) => crypto.createHash('sha256').update(s, 'utf8').digest('hex');

/**
 * @param {object} deps
 * @param {object} deps.gemini        `{ generate({ secret, model, body, signal, timeoutMs }) }` (see gemini.js)
 * @param {object} deps.catalog       `{ forKey(secret) }` model catalog (models.list, cached)
 * @param {object} deps.pacer         `{ acquire(keyId, model, { signal, deadline }), note429(...) }`
 * @param {object} deps.keyStore      `{ pickKey(userId, apiKeyId) → { id, label, model, secret }, incrementUsage(id, n) }`
 * @param {Function} deps.runner      `(path, payload, { signal, timeoutMs }) → data` (callRunner)
 * @param {Function} deps.account     `(sub, path) → void`; throws 429 RATE_LIMITED when the shared bucket is full
 * @param {object} [deps.timeouts]    `{ extractMs, analyzeMs, geminiMs }` per call (DEFAULT_TOOL_TIMEOUTS; V2-T env values from ai.js)
 * @param {object} [deps.log]         console-like; every line goes through redact()
 */
export function createAgentService({ gemini, catalog, pacer, keyStore, runner, account, log = console, now = () => Date.now(), caps = AGENT_CAPS, ttlMs = RUN_TTL_MS, timeouts = DEFAULT_TOOL_TIMEOUTS }) {
  const runs = new Map();
  const activeByUser = new Map();

  function sweep() {
    const t = now();
    for (const [id, run] of runs) {
      if (run.finishedAt && t - run.finishedAt > ttlMs) runs.delete(id);
    }
  }
  const timer = setInterval(sweep, 60_000);
  timer.unref?.();

  function publicView(run) {
    const view = {
      runId: run.id,
      status: run.status,
      fileName: run.fileName,
      documentVersion: run.documentVersion,
      baseHash: run.baseHash,
      steps: run.steps.map(s => ({ ...s })),
      usage: { ...run.usage },
      caps: { editAttempts: caps.editAttempts, runnerCalls: caps.runnerCalls, modelCalls: caps.modelCalls, wallClockMs: caps.wallClockMs },
      createdAt: new Date(run.createdAt).toISOString(),
      ...(run.finishedAt ? { finishedAt: new Date(run.finishedAt).toISOString() } : {}),
    };
    if (run.proposal) view.proposal = { ...run.proposal };
    if (run.verification) view.verification = { ...run.verification, checks: run.verification.checks.map(c => ({ ...c })) };
    if (run.explanation) view.explanation = run.explanation;
    if (run.reason) view.reason = run.reason;
    if (run.errorCode) view.errorCode = run.errorCode;
    return view;
  }

  function addSteps(run, steps) {
    for (const s of steps || []) {
      if (run.steps.length >= MAX_STEPS) return;
      run.steps.push({ kind: s.kind, ok: s.ok ?? null, text: String(s.text).slice(0, 240), at: now() - run.createdAt });
    }
  }

  function start(user, input) {
    sweep();
    const activeId = activeByUser.get(user.id);
    const active = activeId && runs.get(activeId);
    if (active && !TERMINAL.has(active.status)) {
      throw new AppError('An agent run is already in progress. Wait for it to finish or cancel it.', 409, 'AGENT_BUSY');
    }
    const eol = input.fileText.includes('\r\n') ? '\r\n' : '\n';
    const original = input.fileText.replace(/\r\n/g, '\n');
    const run = {
      id: crypto.randomUUID(),
      userId: user.id,
      sub: user.sub,
      status: 'queued',
      createdAt: now(),
      finishedAt: null,
      goal: input.goal,
      fileName: input.fileName,
      selectedCircuit: input.selectedCircuit || null,
      documentVersion: input.documentVersion,
      baseHash: sha256(input.fileText),
      eol,
      original,
      working: original,
      baseline: { n: 0, text: original, range: null, extraction: null, checks: new Map() },
      attempts: [],
      lastExtraction: null,
      steps: [],
      usage: { model: null, keyLabel: null, modelCalls: 0, promptTokens: 0, outputTokens: 0, totalTokens: 0, runnerCalls: 0, editAttempts: 0, elapsedMs: 0 },
      caps,
      apiKeyId: input.apiKeyId,
      controller: new AbortController(),
      stopReason: null,
      proposal: null,
      verification: null,
      explanation: null,
      reason: null,
      errorCode: null,
    };
    runs.set(run.id, run);
    activeByUser.set(user.id, run.id);
    run.done = new Promise((resolve) => setImmediate(() => execute(run).finally(resolve)));
    return publicView(run);
  }

  function owned(user, runId) {
    sweep();
    const run = typeof runId === 'string' ? runs.get(runId) : undefined;
    // Someone else's run is "not found": no way to probe for other users' run ids.
    if (!run || run.userId !== user.id) throw new AppError('Agent run not found (runs expire 15 minutes after they finish).', 404, 'AGENT_NOT_FOUND');
    return run;
  }

  function get(user, runId) {
    const run = owned(user, runId);
    if (!TERMINAL.has(run.status)) run.usage.elapsedMs = now() - run.createdAt;
    return publicView(run);
  }

  function cancel(user, runId) {
    const run = owned(user, runId);
    if (!TERMINAL.has(run.status)) {
      run.stopReason = 'cancelled';
      run.controller.abort();
    }
    return publicView(run);
  }

  // ── the loop ────────────────────────────────────────────────────────────

  async function execute(run) {
    if (run.controller.signal.aborted) return finish(run, 'cancelled');
    run.status = 'running';
    const deadline = run.createdAt + caps.wallClockMs;
    const deadlineTimer = setTimeout(() => {
      run.stopReason ??= 'timeout';
      run.controller.abort();
    }, Math.max(0, deadline - now()));
    const signal = run.controller.signal;
    let declared = null;
    try {
      const key = await keyStore.pickKey(run.userId, run.apiKeyId);
      let model = key.model;
      // Check the model against what the key offers (cached models.list). Network trouble → just try it.
      try {
        const cat = await catalog.forKey(key.secret, { signal });
        if (!model) model = defaultModelFrom(cat.models);
        if (cat.source === 'live' && !cat.models.some(m => m.id === model)) {
          throw new StopRun(modelUnavailableMessage(model), { status: 'failed', code: 'MODEL_UNAVAILABLE' });
        }
      } catch (err) {
        if (err instanceof StopRun) throw err;
        if (signal.aborted) throw err;
        if (err instanceof AppError && (err.code === 'INVALID_API_KEY')) throw new StopRun(err.message, { status: 'failed', code: err.code });
        model ||= defaultModelFrom(null);
      }
      run.usage.model = model;
      run.usage.keyLabel = key.label;

      const ctx = {
        run,
        runner: (path, payload) => callTool(run, path, payload, deadline),
        capReached: (which) => { throw new StopRun(capMessage(which)); },
      };
      const boundary = newBoundary();
      const contents = [{
        role: 'user',
        parts: [{ text: firstUserMessage({ goal: run.goal, fileName: run.fileName, fileText: run.original, selectedCircuit: run.selectedCircuit, boundary }) }],
      }];
      const body = () => ({
        systemInstruction: { parts: [{ text: systemInstruction({ caps }) }] },
        contents,
        tools: [{ functionDeclarations: TOOL_DECLARATIONS }],
        toolConfig: { functionCallingConfig: { mode: 'AUTO' } },
      });

      for (;;) {
        if (signal.aborted) throw new StopRun(null);
        if (run.usage.modelCalls >= caps.modelCalls) throw new StopRun(capMessage('model'));
        try {
          await pacer.acquire(key.id, model, { signal, deadline });
        } catch (err) {
          if (err.code === 'PACE_DEADLINE') throw new StopRun(`Stopped to stay under Gemini's per-minute limit for ${model}: the next request would not fit in the ${caps.wallClockMs / 1000} s run time. Flash-Lite allows more requests per minute.`);
          throw new StopRun(null);
        }
        if (signal.aborted) throw new StopRun(null);
        const res = await gemini.generate({ secret: key.secret, model, body: body(), signal, timeoutMs: Math.min(timeouts.geminiMs, Math.max(1000, deadline - now())) });
        if (res.aborted || signal.aborted) throw new StopRun(null);
        run.usage.modelCalls++;
        // Like Ask: the key's usage_count counts the requests Gemini answered.
        if (res.ok) Promise.resolve(keyStore.incrementUsage(key.id, 1)).catch(() => {});
        const um = res.data?.usageMetadata;
        if (um) {
          run.usage.promptTokens += um.promptTokenCount || 0;
          run.usage.outputTokens += (um.candidatesTokenCount || 0) + (um.thoughtsTokenCount || 0);
          run.usage.totalTokens += um.totalTokenCount || 0;
        }
        if (!res.ok) {
          if (res.status === 429) pacer.note429(key.id, model, res.retryAfterS);
          const err = geminiFailure(res, { model, secret: key.secret });
          throw new StopRun(err.message, { code: err.code, status: err.code === 'GEMINI_RATE_LIMITED' ? undefined : (run.attempts.length ? undefined : 'failed') });
        }
        const candidate = res.data?.candidates?.[0];
        const parts = Array.isArray(candidate?.content?.parts) ? candidate.content.parts : null;
        if (!parts || parts.length === 0) {
          if (candidate?.finishReason === 'MALFORMED_FUNCTION_CALL') {
            contents.push({ role: 'model', parts: [{ text: '(malformed function call)' }] });
            contents.push({ role: 'user', parts: [{ text: 'Your last function call was malformed. Call the tools again with valid arguments.' }] });
            continue;
          }
          throw new StopRun(`Gemini returned no answer (${candidate?.finishReason || res.data?.promptFeedback?.blockReason || 'empty response'}).`);
        }
        // Verbatim, so thought signatures and call ids survive into the next request.
        contents.push({ role: 'model', parts });
        const calls = parts.filter(p => p && p.functionCall);
        if (calls.length === 0) {
          const text = parts.filter(p => typeof p?.text === 'string' && !p.thought).map(p => p.text).join('\n');
          const final = parseFinal(text);
          declared = final.declared;
          run.explanation = final.explanation;
          break;
        }
        const responses = [];
        for (const [i, part] of calls.entries()) {
          const { name, args, id } = part.functionCall;
          let result;
          if (i >= caps.toolCallsPerTurn) {
            result = { response: { ok: false, error: `At most ${caps.toolCallsPerTurn} tool calls per turn.` } };
          } else {
            result = await executeTool(ctx, name, args);
          }
          addSteps(run, result.steps);
          responses.push({ functionResponse: { ...(id ? { id } : {}), name: String(name), response: result.response } });
        }
        contents.push({ role: 'user', parts: responses });
      }
      await finalize(run, declared, deadline);
    } catch (err) {
      if (err instanceof StopRun) {
        if (run.stopReason === 'cancelled') return finish(run, 'cancelled');
        const reason = err.reason ?? (run.stopReason === 'timeout' ? capMessage('time') : 'The run stopped.');
        if (err.stopCode) run.errorCode = err.stopCode;
        if (err.forceStatus === 'failed') { run.reason = reason; return finish(run, 'failed'); }
        return settleUnverified(run, reason);
      }
      if (run.stopReason === 'cancelled') return finish(run, 'cancelled');
      if (run.stopReason === 'timeout' || signal.aborted) return settleUnverified(run, capMessage('time'));
      if (err instanceof AppError) {
        run.errorCode = err.code || null;
        if (err.code === 'RATE_LIMITED') return settleUnverified(run, 'The analysis rate limit (30 runs per minute, shared with the Analyze tab) is reached. Wait a minute and run again.');
        run.reason = err.message;
        return finish(run, run.attempts.length && err.code !== 'NO_API_KEY' ? settleStatus(run) : 'failed');
      }
      log.error?.(`[agent] run ${run.id} crashed: ${redact(err?.message)}`);
      run.reason = 'The agent stopped because of an internal error.';
      return finish(run, 'failed');
    } finally {
      clearTimeout(deadlineTimer);
    }
  }

  function settleStatus(run) {
    return bestAttempt(run) ? 'unverified' : 'failed';
  }

  /** One runner call inside a tool: caps, the shared rate-limit buckets, the run's deadline and cancellation. */
  async function callTool(run, path, payload, deadline) {
    if (run.usage.runnerCalls >= caps.runnerCalls) throw new StopRun(capMessage('runner'));
    await account(run.sub, path);
    run.usage.runnerCalls++;
    const timeoutMs = Math.max(1000, Math.min(path === '/extract' ? timeouts.extractMs : timeouts.analyzeMs, deadline - now()));
    try {
      return await runner(path, payload, { signal: run.controller.signal, timeoutMs });
    } catch (err) {
      if (run.controller.signal.aborted) throw new StopRun(null);
      if (isToolVisible(err)) err.toolVisible = true;
      throw err;
    }
  }

  function capMessage(which) {
    switch (which) {
      case 'edit': return `The edit attempt cap (${caps.editAttempts} per run) is reached.`;
      case 'runner': return `The runner call cap (${caps.runnerCalls} per run) is reached.`;
      case 'model': return `The Gemini request cap (${caps.modelCalls} per run) is reached.`;
      case 'time': return `The time cap (${caps.wallClockMs / 1000} s per run) is reached.`;
      default: return 'A cap is reached.';
    }
  }

  /** The verdict on one attempt: extracted without errors, and the latest result of every goal check. */
  function verdict(attempt) {
    const checks = [...attempt.checks.entries()].map(([key, c]) => ({ check: key, passed: c.passed }));
    const passed = checks.filter(c => c.passed).length;
    const failed = checks.length - passed;
    return { extracted: !!attempt.extraction?.ok, checks, passed, failed };
  }

  /** U3: the last attempt that extracted without errors and scored best on the goal checks. */
  function bestAttempt(run) {
    let best = null;
    let bestScore = -Infinity;
    for (const a of run.attempts) {
      const v = verdict(a);
      if (!v.extracted) continue;
      const score = v.passed - v.failed;
      if (score >= bestScore) { best = a; bestScore = score; }
    }
    return best;
  }

  function proposalFrom(run, attempt, label) {
    const text = run.eol === '\r\n' ? attempt.text.replace(/\n/g, '\r\n') : attempt.text;
    return {
      text,
      fileName: run.fileName,
      baseVersion: run.documentVersion,
      baseHash: run.baseHash,
      attempt: attempt.n,
      label,
      editedLines: attempt.range ? describeLines(attempt.range).replace(/^Edited /, '') : null,
    };
  }

  function verificationOf(run, attempt) {
    const v = verdict(attempt);
    return { verified: false, extracted: v.extracted, checks: v.checks, attempt: attempt.n };
  }

  async function finalize(run, declared, deadline) {
    const attempt = currentAttempt(run);
    // The verification rule needs an error-free extraction after the final edit: run it if the model did not.
    if (attempt.n > 0 && !attempt.extraction && run.usage.runnerCalls < caps.runnerCalls && deadline - now() > 2000) {
      try {
        const r = await runExtraction({ run, runner: (p, payload) => callTool(run, p, payload, deadline) });
        addSteps(run, r.steps);
      } catch (err) {
        if (!(err instanceof StopRun)) throw err;
      }
    }
    const v = verdict(attempt);
    const supported = (attempt.n === 0 ? true : v.extracted) && v.failed === 0;
    if (declared === 'met' && supported) {
      run.verification = { ...verificationOf(run, attempt), verified: true };
      if (attempt.n === 0 || run.working === run.original) {
        run.reason = null;
        run.explanation ||= 'No changes were needed.';
        return finish(run, 'succeeded');
      }
      run.proposal = proposalFrom(run, attempt, 'verified');
      return finish(run, 'succeeded');
    }
    const reason = declared === 'met'
      ? (v.extracted ? 'The agent said the goal was met, but a goal check after the last edit failed.' : 'The agent said the goal was met, but the final version did not run without errors.')
      : declared === 'not-met' ? 'The agent could not meet the goal.' : 'The agent finished without confirming the goal.';
    return settleUnverified(run, reason);
  }

  function settleUnverified(run, reason) {
    const best = bestAttempt(run);
    run.reason = reason;
    if (!best) {
      run.reason = run.attempts.length
        ? `${reason} No attempt ran without errors, so there is nothing to show.`
        : `${reason} No edit was made.`;
      return finish(run, run.attempts.length ? 'failed' : (run.errorCode ? 'failed' : 'unverified'));
    }
    run.proposal = proposalFrom(run, best, 'best');
    run.verification = verificationOf(run, best);
    return finish(run, 'unverified');
  }

  function finish(run, status) {
    if (TERMINAL.has(run.status)) return;
    run.status = status;
    run.finishedAt = now();
    run.usage.elapsedMs = run.finishedAt - run.createdAt;
    if (status === 'cancelled') { run.proposal = null; run.reason = 'Cancelled.'; }
    if (activeByUser.get(run.userId) === run.id) activeByUser.delete(run.userId);
    run.original = null;    // keep memory small; the proposal carries what the client needs
    run.baseline = null;
    run.attempts = run.attempts.map(a => ({ ...a, text: null }));
    run.lastExtraction = null;
    run.working = null;
  }

  return {
    start, get, cancel,
    /** Tests: the run's promise, the raw run. */
    _wait: (runId) => runs.get(runId)?.done,
    _runs: runs,
    dispose() { clearInterval(timer); for (const r of runs.values()) r.controller.abort(); },
  };
}

export { RATE_LIMIT_MESSAGE };
