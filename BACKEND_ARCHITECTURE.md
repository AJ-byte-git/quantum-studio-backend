# QUANTUM STUDIO Backend — Architecture Guide

## 📋 Overview

This document describes the architecture of the QUANTUM STUDIO Node.js/Express backend, focusing on:

- Application bootstrap and startup sequence
- Route handlers and request flow
- Service layer and business logic
- Database schema and persistence
- External service integrations
- Security and authentication
- Error handling and resilience
- Performance and optimization

**Document Version**: 2.3 (circuit endpoints `/api/circuit/*`, qiskit-runner sandbox, self-host setup, source lines + drawing map on `/extract`, quantum diagnostics, `bodyLines`, error `line`)  
**Last Updated**: 2026-11-09

For installing and running the backend, see [README.md](README.md). Variables are listed in `.env.example`.

---

## 🏗️ High-Level Architecture

```text
┌──────────────────────────────────────────────────────────┐
│         QUANTUM STUDIO BACKEND (Node.js/Express)             │
├──────────────────────────────────────────────────────────┤
│                                                            │
│  Entry: src/index.js                                     │
│    ├─ Boot Sequence                                      │
│    │  ├─ Validate Environment                            │
│    │  ├─ Connect Redis                                   │
│    │  ├─ Setup Sessions                                  │
│    │  ├─ Configure Keycloak                              │
│    │  └─ Listen on HOST:PORT (default 127.0.0.1:3000)    │
│    │                                                       │
│    ├─ Middleware Stack                                   │
│    │  ├─ CORS (only if CORS_ORIGINS is set)              │
│    │  ├─ JSON Parser (1 MB on /api/circuit, else 100 KB) │
│    │  ├─ Session Handler                                 │
│    │  ├─ Keycloak Auth                                   │
│    │  └─ Error Handler (global)                          │
│    │                                                       │
│    └─ Routes (mounted in order)                          │
│       ├─ /api/auth/* (Auth routes)                       │
│       ├─ /api/circuit/* (Extract + analyze, rate-limited)│
│       ├─ /api/ai/* (Chat)                                │
│       ├─ /api/users/* (User management)                  │
│       ├─ /api/api-keys/* (Key storage)                   │
│       ├─ /api/practice/* (Exercise tracking)             │
│       ├─ /api/progress/* (Progress sync)                 │
│       ├─ /api/projects/* (Project management)            │
│       ├─ /api/challenges/* (Daily challenges)            │
│       ├─ /api/analytics/* (Usage analytics)              │
│       └─ /health (Health check)                          │
│                                                            │
│  Services (Business Logic)                               │
│    ├─ UserService (CRUD, sync)                           │
│    ├─ qiskitRunner.callRunner (timeout, client abort)    │
│    ├─ Encryption (AES-256-GCM, src/config/encryption.js) │
│    └─ Route-specific services                            │
│                                                            │
│  Middleware (Cross-cutting concerns)                     │
│    ├─ errorHandler (Global error catching)              │
│    ├─ auth.js (protect, getUser), ensureUser.js          │
│    ├─ rateLimit.js (extract 300/min, analyze 30, live 120)│
│    └─ Other middleware                                   │
│                                                            │
└──────────────────────────────────────────────────────────┘
    │                   │              │              │
    ▼                   ▼              ▼              ▼
┌─────────┐       ┌─────────┐   ┌──────────┐  ┌──────────┐
│Keycloak │       │PostgreSQL   │  Redis   │  │ qiskit-  │
│(OIDC)   │       │(Database)   │ (Cache)  │  │ runner   │
│         │       │             │          │  │(Python)  │
└─────────┘       └─────────┘   └──────────┘  └──────────┘
                         │
                    ┌────┴─────┐
                    ▼          ▼
                  Tables    Migrations
```

---

## 🚀 Boot Sequence

### Startup Flow

```javascript
// src/index.js

1. Load environment variables
   └─ process.env.* via 'dotenv/config' (reads .env; see .env.example)

2. Create Express app
   ├─ CORS: off by default; enabled only for the origins listed in CORS_ORIGINS
   └─ JSON body parsers (1 MB on /api/circuit, default 100 KB elsewhere)

3. async start():
   ├─ Validate critical environment (fail fast, see below)
   ├─ Connect Redis (sessions)
   ├─ Session middleware (Redis store) + Keycloak middleware
   ├─ Mount routes
   ├─ Mount the global error handler
   └─ app.listen(PORT, HOST)
```

Knex (`src/config/db.js`) does not connect at boot; the pool opens its first connection on the first query. A wrong database setting therefore shows up as a failing request (or a failing `npm run migrate:*`), not as a startup error.

### Routes (mounted in this order)

```
/                   → { message, health }
/health             → { status: "ok", timestamp }
/api/auth/*         → Keycloak login / callback / exchange / refresh / logout / me / token
/api/projects/*     → Project sync
/api/users/*        → Users
/api/api-keys/*     → Encrypted AI provider keys
/api/analytics/*    → Usage events
/api/practice/*     → Exercise attempts
/api/progress/*     → Learning progress
/api/challenges/*   → Daily challenge and streak
/api/ai/*           → Chat (Gemini)
/api/circuit/*      → Extract + analyze (qiskit-runner)
```

(`src/routes/announcements.js` exists but is not mounted. It is dead code: the `announcements` table was dropped on purpose by `20260505_drop_announcements.js` and is not recreated, and the route queries columns, such as `content` and `target_role`, that no migration ever created.)

### Listening Address

```javascript
const PORT = process.env.PORT || 3000;
const HOST = process.env.HOST || '127.0.0.1';
app.listen(PORT, HOST, ...);
```

The API binds to loopback by default, so it is reachable only from the same machine. Set `HOST=0.0.0.0` only if the API ever runs inside a container.

### Fail-Fast Validation

```javascript
// Before any request handling (src/index.js)
const requiredEnv = ['KEYCLOAK_URL', 'KEYCLOAK_REALM', 'KEYCLOAK_CLIENT_ID', 'ENCRYPTION_KEY', 'SESSION_SECRET', 'REDIS_URL'];
// plus: DATABASE_URL or DB_HOST
// Missing -> throws "Missing critical environment variables: ..." and the process exits
const runtime = validateRuntimeConfig();   // V2-T, src/config/runtime.js: optional timeouts and pacing
// Invalid -> throws "Invalid environment: EXTRACT_TIMEOUT_MS must be a whole number from 1000 to 120000 (got ...)"
console.log(describeRuntimeConfig(runtime));   // one line, numbers only
// After listen(): checkRunnerLayering() reads the runner's /health `limits` and warns when a Node timeout is not longer
```

**Runtime knobs** (`src/config/runtime.js`, V2-T; all optional, defaults = the values before V2-T): `EXTRACT_TIMEOUT_MS` 8000 (1000–120000), `ANALYZE_TIMEOUT_MS` 25000 (1000–600000), `AGENT_TIMEOUT_MS` 120000 (10000–1800000, the agent's wall-clock cap), `GEMINI_TIMEOUT_MS` 30000 (1000–300000), `GEMINI_RPM_FLASH_LITE` 15 and `GEMINI_RPM_OTHER` 5 (1–10000, Agent pacing). `runtimeConfig()` reads them once and is used by `circuit.js`, `gemini.js` (default request timeout, `perMinuteLimit`) and `ai.js` (the agent's `caps.wallClockMs` and per-call `timeouts`). **Layering rule**: runner < Node < extension. The unauthenticated `GET /health` reports `timeouts: { extractMs, analyzeMs }` so the extension can check its side.

`ENCRYPTION_KEY` is only checked for presence here. Its format (exactly 64 hex characters) is enforced when a key is first encrypted, in `src/config/encryption.js`.

---

## 📡 Request Flow

### Complete Request Lifecycle

```
HTTP Request from Frontend
    ↓
CORS Middleware (only when CORS_ORIGINS is set)
    ↓
JSON Parser Middleware
    ├─ Parse body (1 MB limit on /api/circuit, 100 KB otherwise)
    └─ Attach to req.body
    ↓
Session Middleware
    ├─ Retrieve session from Redis
    └─ Attach to req.session
    ↓
keycloak.middleware()    (logout handling only; the client is bearer-only)
    ↓
Route
    ├─ Public route → handler
    └─ Protected route → `protect` (keycloak.protect()):
        ├─ validates the signed Bearer JWT
        ├─ valid   → req.kauth.grant populated, continue
        └─ missing / invalid / expired → plain-text 403 "Access denied"
    ↓
[ensureUser]   upserts the Keycloak user into `users`, sets req.localUser
    ↓
Handler: validate input, call services / Knex, respond
    ↓
Response sent to Frontend

OR (on error)

    ↓
Error thrown (AppError or native Error), forwarded by catchAsync / next(err)
    ↓
Global Error Handler (src/middleware/errorHandler.js)
    ↓
Client receives: { "status": "fail" | "error", "error": "<message>", "code"?: "<CODE>" }
```

---

## 🔌 Route Structure

### Auth Routes (`/api/auth/*`)

**Files**: `src/routes/auth.js` (me, token, browser logout), `src/routes/authFlow.js` (the sign-in token flow), `src/services/authStore.js` (Redis records)

```
GET    /api/auth/login?redirect=<url>&nonce=<n>  → Validate the redirect, store state + PKCE verifier, redirect to Keycloak
GET    /api/auth/callback                        → Single-use state, code exchange, tokens parked under a one-time code
POST   /api/auth/exchange   { code }             → The tokens, once
POST   /api/auth/refresh    { refreshToken }     → New tokens (30/min per IP)
POST   /api/auth/logout     { refreshToken }     → 204; ends the Keycloak session (+ offline session)
GET    /api/auth/logout                          → Browser logout, kept for compatibility (answered by keycloak-connect's logout handler)
GET    /api/auth/logged-out                      → "Signed out" page
GET    /api/auth/me                              → Current user profile (protected; upserts the user)
GET    /api/auth/token                           → Raw access token of the current grant (protected)
```

**Flow** (the `redirect` URL is a short-lived local HTTP server started by the extension):

```
User clicks "Sign in" in VS Code
    ↓
Extension starts a local server on 127.0.0.1:<port>/callback/<random secret> and opens
    http://localhost:3000/api/auth/login?redirect=<that URL>&nonce=<n>
    ↓
Backend accepts `redirect` only if it is http://127.0.0.1:<port>/… or http://localhost:<port>/…
(explicit port; anything else → 400). It makes a random 256-bit `state` and a PKCE verifier,
stores { redirect, nonce, verifier } in Redis (auth:state:<state>, 10 min), and redirects to
    ${KEYCLOAK_URL}/realms/${KEYCLOAK_REALM}/protocol/openid-connect/auth
    (client_id, redirect_uri=http://localhost:<PORT>/api/auth/callback, state=<random>,
     scope=openid profile email offline_access, code_challenge=S256(verifier))
    ↓
User authenticates with Keycloak
    ↓
Keycloak redirects to /api/auth/callback?code=...&state=...
    ↓
Backend takes and deletes auth:state:<state> (single use; unknown or expired → 400 page),
POSTs the code + code_verifier + KEYCLOAK_CLIENT_SECRET to the realm's token endpoint
    ↓
Backend stores { accessToken, refreshToken, expiresIn, refreshExpiresIn } in Redis under a random
one-time auth:code:<code> (60 s) and shows a "Signed in" page that goes to <redirect>?code=<code>&nonce=<n>
(no token is ever in a URL)
    ↓
Extension's local server checks the path secret and nonce, then POSTs { code } to /api/auth/exchange
    ↓
Extension stores both tokens in SecretStorage; all later requests send Authorization: Bearer <access token>
    ↓
About a minute before the access token ends (or after a 401/403) the extension POSTs { refreshToken }
to /api/auth/refresh, which calls Keycloak with grant_type=refresh_token (client id + secret stay here)
```

**Redis keys** (written only through the API's own Redis client; read with `GETDEL`, so each is single use; **needs Redis 6.2+**):

| Key | Value | TTL |
|-----|-------|-----|
| `auth:state:<state>` | `{ redirect, nonce, verifier }` | 10 minutes |
| `auth:code:<code>` | `{ accessToken, refreshToken, expiresIn, refreshExpiresIn }` | 60 seconds |

**Error codes** (JSON envelope `{ status, error, code }`):

| Code | Status | When |
|------|--------|------|
| `VALIDATION_ERROR` | 400 | `redirect` not a loopback URL with a port, bad `nonce`, bad body |
| `INVALID_AUTH_CODE` | 400 | `/exchange` with an unknown, used, expired or malformed code |
| `REFRESH_EXPIRED` | 401 | `/refresh`: Keycloak says `invalid_grant` (idle for 30 days, signed out, revoked). The client must sign the user out |
| `AUTH_UNAVAILABLE` | 502 | `/refresh` or `/logout`: Keycloak unreachable or refused for a reason that isn't the user's. The client keeps its tokens and retries later |
| `RATE_LIMITED` | 429 | More than 30 token requests a minute from one IP |

**Logging**: tokens, codes, `state`, PKCE verifiers and the client secret are never logged, and request bodies of `/exchange`, `/refresh` and `/logout` are never echoed. The error handler logs the method and path without the query string (the callback URL carries a code). Keycloak failures are logged as a status and the OAuth error name only. Bodies on these routes are limited to 16 KB.

**Logout**: `POST /logout` calls Keycloak's logout endpoint with the refresh token, then its revoke endpoint, which together end the session and the offline session. It answers 204 even if Keycloak no longer knows the token, and 502 `AUTH_UNAVAILABLE` only when Keycloak can't be reached. In `src/index.js` the `keycloak-connect` logout handler (which answers the path `/api/auth/logout` for every method with a browser redirect) is skipped for POST so this route is reached; GET keeps its old behaviour.

`KEYCLOAK_URL` has **no** `/auth` prefix on Keycloak 24 (for example `http://localhost:8080`). The redirect URI `http://localhost:3000/api/auth/callback` must be registered on the Keycloak client; see the README ("Keycloak setup").

### Circuit Endpoints (`/api/circuit/*`)

**Files**: `src/routes/circuit.js`, `src/services/qiskitRunner.js`, `src/middleware/rateLimit.js`
**Contract**: section 12 of the maintainers' UI design spec (`docs/planning/UI_DESIGN_SPEC.md`, not part of this repository). The summary below is self-contained.

```
POST   /api/circuit/extract       (protected, 300 req/min)   { code }
POST   /api/circuit/simulate      (protected, 30 req/min*)   { code, circuit, shots = 1000, seed?, target?, parameterValues? }
POST   /api/circuit/statevector   (protected, 30 req/min*)   { code, circuit, parameterValues? }
POST   /api/circuit/noise         (protected, 30 req/min*)   { code, circuit, model, p, shots = 1000, seed?, target?, parameterValues? }   (model "device" + target, no p: V2-F5)
POST   /api/circuit/optimize      (protected, 30 req/min*)   { code, circuit, level = 2, target?, parameterValues? }
POST   /api/circuit/inspect       (protected, 120 req/min**)   { code, circuit, parameterValues? }   (V2-F1, State Inspector)
POST   /api/circuit/observable    (protected, 120 req/min**)   { code, circuit, observable, parameterValues? }   (V2-F4, ⟨O⟩)
POST   /api/circuit/sweep         (protected, 30 req/min*)   { code, circuit, observable, parameter, start, stop, points, parameterValues? }   (V2-F4)
POST   /api/circuit/equivalence   (protected, 30 req/min*)   { code, circuitA, circuitB, parameterValues? }   (V2-F6, do two circuits do the same thing?)
GET    /api/circuit/devices       (protected, 60 req/min)    -                                                  (V2-F5, the fake IBM devices; cached 1 h)
* simulate, statevector, noise, optimize, sweep and equivalence share one bucket (on-demand runs); /devices has its own light bucket
** inspect and observable share their own "interactive" bucket: the extension re-runs them by itself while a slider moves
```

**Flow** (every route: `protect` → limiter → handler):

```
Extension sends { code, circuit?, …params } with Authorization: Bearer <JWT>
    ↓
keycloak-connect protect()          no/expired token → 403 "Access denied" (plain text)
    ↓
express-rate-limit (key: Keycloak sub, fallback IP)   → 429 RATE_LIMITED + Retry-After
    ↓
Validation: code 1–100,000 code points, circuit ^[A-Za-z_][A-Za-z0-9_]*$,
            shots 1–100,000, p 0–0.5, level 0–3, model ∈ 5 models (+ "device", which needs a device `target` and takes no `p`), seed safe integer,
            parameterValues (every analysis route): object of ≤ 1,000 { name (1–200 code points): finite number },
            observable: non-empty string, ≤ 1,000 code points (the runner owns the syntax rules),
            sweep: parameter (1–200 code points), start/stop finite and different, points integer 2–50,
            equivalence: circuitA and circuitB, both Python variable names (the same name twice is fine; `circuit` is not read)
            target (simulate, optimize, and noise with model "device"): `{ type: "ideal" }` (or absent: today's request) or `{ type: "device", name }`, name ^[A-Za-z0-9_]{1,64}$;
            the runner owns the device list (an unknown name → 400 VALIDATION_ERROR) and the device limits (→ 422 LIMIT_EXCEEDED, passed through),
            → 400 VALIDATION_ERROR / 413 PAYLOAD_TOO_LARGE
    ↓
callRunner(path, payload, { timeoutMs, res })
    POST ${QISKIT_RUNNER_URL, default http://localhost:5001}/<op>   (.env.example: http://127.0.0.1:5001)
    EXTRACT_TIMEOUT_MS (8 s) for /extract, ANALYZE_TIMEOUT_MS (25 s) for analysis and /devices; aborted if the client disconnects
    ├─ connection refused     → 502 RUNNER_UNAVAILABLE
    ├─ runner 503 RUNNER_BUSY → 503 RUNNER_BUSY + Retry-After (passed through; transient)
    ├─ any other runner 5xx   → 502 INTERNAL_ERROR (runner's message passes through)
    ├─ invalid JSON body      → 502 INTERNAL_ERROR
    ├─ no answer in time      → 504 RUNNER_TIMEOUT
    └─ runner 4xx/422         → passed through with its code (and `line`, for a runtime error in the user's code;
                                 `parameters`, the unbound names, for UNBOUND_PARAMETERS)
    ↓
200: /extract → { success, circuits, error };  analysis → { success, circuit, result, meta }
```

### qiskit-runner (`qiskit-runner/`, port 5001)

| Module | Role |
|--------|------|
| `app.py` | Flask app served by gunicorn (`gthread`): `/health`, `GET /devices`, `/extract`, `/simulate`, `/statevector`, `/noise`, `/optimize`, `/inspect`, `/observable`, `/sweep`, `/equivalence`. Validates requests, runs each one as a job in the warm pool with a timeout (`EXEC_TIMEOUT` 5 s for extract, `ANALYZE_TIMEOUT` 20 s for analysis), and maps the outcome to an HTTP status and error code |
| `pool.py` | The warm pool (execution model below): forkserver with Qiskit preloaded, one fresh process per job, job slots (`MAX_CONCURRENT_JOBS`), timeout and process-group kill, self-healing, `/health` pool info |
| `job.py` | Runs inside each job process: own session, stripped environment, not dumpable, fd-level output isolation, then the extractor or analyzer; sends one JSON result frame back through a pipe |
| `sandbox.py` | Imported inside the job process: executes the user code in a fresh namespace, keeps user output away from the result channel at fd level, turns failures into error codes (with the line of a runtime error, and a plain-English message for compose/append width mistakes), finds circuits and computes stats. For `/extract` it also records the source line of every instruction, including those inside control-flow blocks (`lines`, `bodyLines`, below) |
| `circuit_extractor.py` | `/extract`: `name, qasm, textDraw, num_qubits, num_gates, framework, depth, tCount, twoQubitGates, numClbits, unusedQubits, hasMeasurements, ops, lines, drawingMap, creationLine, diagnostics, parameters` per circuit, in definition order |
| `diagnostics.py` | `/extract`: the quantum lint rules (registry; `diagnostics` below) |
| `drawing_map.py` | `/extract`: `textDraw` plus `drawingMap`, the characters of the drawing each instruction occupies (below) |
| `circuit_analyzer.py` | Simulate (AerSimulator; `measure_all` on a copy if the circuit has no measurements), statevector (final measurements removed, ≤ 64 terms), noise (5 Aer noise models on the circuit transpiled to `rz, sx, x, cx` at level 0; Hellinger fidelity), optimize (preset pass manager, level 0 vs requested level, plus the `selfCheck` of `equivalence.py`), inspect (`inspector.py`; the user code runs with line tracking on, for each step's `line`), observable and sweep (`observable.py`), equivalence (`equivalence.py`). It binds `parameterValues` for the ops that do not bind themselves (below) |
| `inspector.py` | `/inspect`: the step-through State Inspector (below): the state after every instruction of one circuit, with top amplitudes and per-qubit Bloch vectors |
| `binding.py` | The one parameter binder every analysis op uses, and the `parameters` list of `/extract` (Parameters, below) |
| `observable.py` | `/observable` and `/sweep`: the observable parser (two syntaxes), final-measurement stripping, exact ⟨O⟩ (below) |
| `equivalence.py` | `/equivalence` and the Optimize `selfCheck`: the reusable `compare_circuits` API (Equivalence, below) |
| `device_catalog.py` | The 5 curated fake IBM devices and the device limits (plain data, no Qiskit: `app.py` validates `target` against it) (Devices, below) |
| `devices.py` | The device side of `target`: loading, `GET /devices`, routing with the chip's real topology, the active-qubit reduction, the map, the noise model of the chip's measured errors, the cost guard (Devices, below) |
| `device_preload.py` | Imported by the device lane's forkserver only: loads the 5 backends once |

Limits (set in `docker-compose.yml`): `MAX_SIM_QUBITS` 20, `MAX_SV_QUBITS` 16, `MAX_CONCURRENT_JOBS` 4, `cpus` 1.0, memory 1 GB, `pids` 256 (processes + threads); optional `MAX_DEVICE_JOBS` (default = `MAX_CONCURRENT_JOBS`: at most this many device jobs at once). The device caps (10 / 14 qubits, 2,000 shots, Optimize 15) are in `device_catalog.py`. Raising a qubit cap roughly doubles the memory needed per extra qubit. The runner is published on `127.0.0.1:5001` only. Image `python:3.12.16-slim` with pinned `qiskit==2.6.2`, `qiskit-aer==0.18.2`, `qiskit-ibm-runtime==0.52.1` (V2-F5: only its offline fake devices are used), `python-dateutil==3.0.0`, `flask==3.1.3`, `gunicorn==26.2.0` (`requirements.txt`); since V2-T **every** package of the venv, transitive ones and pip included, is pinned by `constraints.txt` (`pip install -r requirements.txt -c constraints.txt`; how to update it: README, "Runner dependencies"). `thread_cap.py` sizes the thread pools; `gunicorn_conf.py` starts all request threads at boot.

Build and start (on some networks `docker compose build` hangs at pip because PyPI times out over IPv4; building with host networking avoids it):

```bash
docker build --network host -t quantum-studio-backend-qiskit-runner ./qiskit-runner
docker compose --profile qiskit up -d qiskit-runner
curl -s localhost:5001/health
# {"limits":{"analyzeTimeoutS":20,"execTimeoutS":5,"threads":1},
#  "pool":{"deviceLane":{"devices":5,"inFlight":0,"max":4,"started":true},"inFlight":0,"max":4,
#          "preloaded":["qiskit","qiskit_aer","qiskit.quantum_info","qiskit.transpiler","numpy","sandbox","diagnostics","binding"],"ready":true},
#  "python":"3.12.16","qiskit":"2.6.2","status":"ok"}
```

#### Execution model (warm pool, `pool.py` / `job.py`)

Importing Qiskit takes about a second, so the runner does it once instead of in every request:

- **Forkserver.** gunicorn's worker starts a multiprocessing *forkserver* at boot. It imports `PRELOAD_MODULES` once (`qiskit`, `qiskit_aer`, `qiskit.quantum_info`, `qiskit.transpiler`, `numpy`, and the runner's own `sandbox`, `diagnostics` and `binding`; one list in `pool.py`) and stays single-threaded, so forking it is safe.
- **Two lanes (V2-F5).** The fake devices (`qiskit_ibm_runtime.fake_provider`, ~110 MB once loaded) are *not* preloaded into that forkserver: measured, a forkserver that holds them makes every fork ~3.6 ms slower and every `/extract` job ~7 ms slower (13 → 20 ms), because a fork copies the address space. Device jobs fork from a second **device lane**, a second `multiprocessing.forkserver.ForkServer` instance that preloads the same modules plus `device_preload` (the 5 backends), started at boot since V2-T (before: on the first device job) and kept. Both lanes share the job slots, the timeouts and every other rule; `MAX_DEVICE_JOBS` (default = `MAX_CONCURRENT_JOBS`) caps device-lane jobs at once (`RUNNER_BUSY` beyond it). The lean forkserver, and so `/extract`, is unchanged.
- **Every analysis job uses the device lane (V2-T).** qiskit-ibm-runtime registers transpiler stage plugins, so the first `transpile()` in a process imports the whole package (~1.1 s) while stevedore loads them: every ideal `/simulate`, `/noise`, `/optimize` and `/equivalence` job paid it (Bell `/simulate` p50 1.19 s, against 131 ms in V2-GA). The device lane already has the package imported, so all analysis jobs fork from it, and only `/extract` uses the lean lane. Preloading the package into the lean lane instead was measured too: it fixed `/simulate` but cost +6 ms on every `/extract`. Measured after (1 CPU): Bell `/simulate` 122 ms, `/extract` 14 ms (unchanged), idle 257 MiB (both lanes up).
- **Thread cap (V2-T).** `thread_cap.apply()` runs in the worker before the forkserver starts and sets `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS` and `MKL_NUM_THREADS` to `ceil(quota / period)` from cgroup `cpu.max` (v1 fallback; no quota or unreadable → 1; an explicit `OMP_NUM_THREADS` wins). The job's stripped environment carries them too (libraries user code loads later), and every `AerSimulator` the runner builds gets `max_parallel_threads`. Before, numpy started one OpenBLAS thread per host CPU and Aer ran one OpenMP thread per host CPU inside a 1-CPU cgroup, which was throttled: 4 concurrent `/noise` peaked at 106 processes + threads and took 11.6 s; after, 30 and 1.1 s. `/health` → `limits.threads`.
- **Fork bombs and the pids cap (V2-T).** `run()` first checks the cgroup headroom (`pids.max − pids.current` < 16 → `RunnerBusy`, 503), so the forkserver is never asked to fork into EAGAIN (which would kill it); a job that fails to start at the cap is also `503 RUNNER_BUSY`. Job processes run under `SCHED_IDLE`, so a bomb's spinning children cannot starve the request threads (`/health` and the refusals answer in < 0.1 s). A **stray sweeper** thread (started at boot, so it never needs a new thread at the cap) runs after every job and every 10 s and kills each process whose ancestry no longer leads to the worker: orphans re-parented to PID 1, e.g. bomb children that called `os.setsid()` and so escaped `killpg`. It runs only when PID 1 is gunicorn and our parent (never on a host). `gunicorn_conf.py` starts all 16 request threads at worker boot, so taking a connection never needs a new thread. Tested end to end by `test_forkbomb.py` (throwaway container with the compose limits; before V2-T a `setsid` bomb left the runner dead until the container restarted).
- **One brand-new process per request.** Every job is forked from the forkserver (copy-on-write, ready in milliseconds), handles one request, and exits. A process is never reused, so user code cannot leak globals or monkeypatches into the next request. In the child, `job.py` calls `os.setsid()` (own process group), resets `os.environ` to the stripped environment (`PATH`, `HOME=/tmp`, `PYTHONDONTWRITEBYTECODE`, `PYTHONUNBUFFERED`), makes itself not dumpable, points fd 0/1 at `/dev/null` and fd 2 at a pipe to the parent, then runs the extractor or analyzer.
- **Result channel.** The child writes one length-prefixed JSON frame to a pipe; the parent parses it with `json.loads` and never unpickles data from a job. The parent reads the pipe *before* waiting for the child (large results cannot deadlock) and stops at the deadline.
- **Ending a job.** The parent always kills the child's whole process group (`os.killpg`), which also removes anything the user code spawned. Past the timeout the request returns `422 EXECUTION_TIMEOUT`.
- **Concurrency.** A `BoundedSemaphore(MAX_CONCURRENT_JOBS)` (default 4) limits running jobs. A request waits up to 2 s for a slot, then gets **`503 { success: false, code: "RUNNER_BUSY", error: "Runner busy, try again." }`** with `Retry-After: 1`. The Node API passes this through as `503 RUNNER_BUSY` (with `Retry-After`), and the extension treats it as transient.
- **gunicorn layout: 1 worker × 16 threads.** Each worker process would start its own forkserver (Qiskit loaded again), and the semaphore lives inside the process, so one worker makes `MAX_CONCURRENT_JOBS` the limit for the whole container. Threads beyond the 4 running jobs wait for a slot or answer `/health`. With fewer threads, a burst would queue inside gunicorn before reaching the semaphore and wait longer than 2 s. gunicorn runs as `python -m gunicorn` because multiprocessing would otherwise re-run the gunicorn launcher script in every job process. Don't add `--preload`: the forkserver must belong to the worker that uses it.
- **Self-healing.** If the forkserver dies, the next job starts a new one (about 1 s), and `/health` shows `ready: false` until then. Jobs running at that moment fail with `500 INTERNAL_ERROR` (Node: `502 INTERNAL_ERROR`).
- **Crashes.** A job killed by a signal (segfault, abort, out-of-memory kill) is caused by the user code: `422 EXECUTION_ERROR` "Your code crashed the Python process (signal 11, segmentation fault)." A job that exits without a result for any other reason is `500 INTERNAL_ERROR`. (V1 answered a segfault with a timeout on hosts that collect core dumps; job processes are not dumpable, so the crash is reported at once.)
- **`/health` → `pool`**: `ready` (forkserver running and its preload verified), `preloaded` (the modules the forkserver actually imported), `inFlight` (jobs running now), `max` (`MAX_CONCURRENT_JOBS`), `deviceLane` (`started`, `devices` loaded, `inFlight`, `max`; V2-F5). **`/health` → `limits`** (V2-T): `execTimeoutS`, `analyzeTimeoutS` (read by Node's layering check) and `threads`.

Measured on the Bell circuit (1 CPU, 2026-11-08): `/extract` p50 15 ms (was 785 ms with a subprocess per request), `/simulate` 1000 shots p50 171 ms (was 900 ms), idle container memory 111 MiB (was 197 MiB), peak under 4 concurrent `/noise` 178 MiB (was 452 MiB).

The image byte-compiles the runner's modules at build time (`python -m compileall /app`). Every job process imports the extractor or analyzer itself, and with the read-only filesystem and `PYTHONDONTWRITEBYTECODE` nothing would cache their bytecode, so each request would compile them from source again.

#### Source lines and drawing map (`/extract`: `lines`, `drawingMap`)

Two additive fields per circuit let the extension link editor lines and Canvas gates both ways.

**`lines`**: an array parallel to `qc.data`, one entry per instruction: `{ "line": 7, "callLines": [7, 12] }`, or `null` when the origin is unknown (the whole field is `null` only if the runner hit an internal error). Lines are 1-based lines of the submitted code. `line` is the innermost `<user_code>` frame when the instruction was added; `callLines` lists every `<user_code>` frame, innermost first (so `callLines[0] == line`; for a gate inside a helper function, the call sites follow). Longer chains keep the innermost and outermost 8.

How it is recorded (`sandbox.install_line_tracking()`, called by `run_user_code(code, track_lines=True)` inside the job process only, so it never leaks into another request): in Qiskit 2.6.2 every gate method, `append()`, `measure`/`barrier`/`reset` and the control-flow methods end in `QuantumCircuit._append`, and `compose()` of a circuit copies in bulk through `_OuterCircuitScopeInterface.extend`. Both are wrapped (call the original, then note the line) in a side table keyed by circuit `id()` and checked by weakref; nothing is added to the circuits. Rules:

| Code | `line` of the resulting instructions |
|------|--------------------------------------|
| `qc.h(0)` | that line |
| A `for` loop adding gates | the line inside the loop, shared by all of them |
| A helper function called twice | the line inside the helper; `callLines` adds each call site |
| `qc.compose(sub, …)` / `qc.append(sub.to_gate(), …)` | the compose/append line (all composed instructions share it) |
| `compose(…, front=True)` | the new instructions take the compose line; the existing ones keep theirs |
| `QFT(4)` and other library circuits | the line that built the circuit, also when Qiskit builds it lazily later (`BlueprintCircuit._build`) |
| `with qc.if_test(…)` / `for_loop` / `while_loop` / `switch` / `box` (+ `else_`) | the whole block is one instruction of the outer circuit, at its `with qc.…` line |
| `qc.copy()`, `copy.deepcopy(qc)`, `qc.compose(…)` returning a new circuit | the copy keeps the original's lines |
| `transpile(qc)`, `qc.decompose()`, `qc.inverse()`, Rust-built library functions (`real_amplitudes`, …) | every instruction takes the line of that call |
| Edits through `qc.data` (`insert`, item assignment, `qc.data = …`) | re-aligned with the data; instructions that cannot be matched are `null` |

**`bodyLines`** (V2-F3): a control-flow instruction (`if_else`, `for_loop`, `while_loop`, `switch_case`, `box`) keeps its own `line` (the `with qc.…` line) and also gets the lines of what is inside it. `bodyLines` has **one list per block** of the operation, in the order of `op.blocks` (`if_else`: the `if` body, then the `else` body when there is one; `switch_case`: one per case; loops: one), and each list is **parallel to that block's `data`** and shaped like `lines`, so a nested block carries its own `bodyLines`:

```json
{ "line": 5, "callLines": [5],
  "bodyLines": [
    [ { "line": 6, "callLines": [6] },
      { "line": 7, "callLines": [7], "bodyLines": [[ { "line": 8, "callLines": [8] } ]] } ],
    [ { "line": 10, "callLines": [10] } ]
  ] }
```

(`with qc.if_test(…) as else_:` on line 5, `qc.x(1)` on 6, a nested `with qc.if_test(…)` on 7 containing `qc.z(2)` on 8, `with else_:` with `qc.y(1)` on 10). An entry is `null` where the origin is unknown. Inside a block `QuantumCircuit._append` is not used (the builder scope receives the instruction), so the tracker also wraps `ControlFlowBuilderBlock.append/extend/build/copy`: the lines of a block are kept per builder block and handed to the body circuit when it is built. The body lines of an instruction are read at the moment it is appended, because Qiskit rebuilds the body circuits of a stored operation from its Rust data when `qc.data[i].operation` is read, which loses a side table keyed by circuit identity. An `if`/`switch` inside a loop is a placeholder until the loop is built; its lines come from the records of its unbuilt blocks.

**`creationLine`**: the line of the statement that created the circuit (`qc = QuantumCircuit(…)`, or `q = QFT(4)` for a library circuit; inside a helper function, the line inside the helper), or `null`. Circuit-wide diagnostics are anchored on it.

**`drawingMap`**: `[{ "index": 3, "spans": [{ "row": 2, "colStart": 11, "colEnd": 16 }, …] }, …]`: instruction `index` (into `qc.data` and `lines`) occupies those characters of `textDraw`. `row` is a 0-based line of `textDraw.split("\n")`; `colStart`/`colEnd` are 0-based, end-exclusive offsets in code points (JavaScript readers index `Array.from(row)`, not UTF-16 units). `textDraw` is unchanged (still Qiskit's default text drawing, folded at 80 columns); the map follows the fold groups. Spans cover what the gate draws: boxes, control dots, connectors on the wires it crosses, measurement arrows; a control-flow block owns its boxes and the gates of its body. Vertically adjacent gates can share a border row, so spans of different instructions may overlap. Instructions that are not drawn (no qubits) have no entry. `drawingMap` is `null` when the drawing failed or any internal check failed; the runner never returns a map it could not verify.

How it is built (`drawing_map.draw_with_map()`): the `TextDrawing` instance that `qc.draw(output="text")` returns gets observing wrappers on `_node_to_gate` / `add_control_flow` (which elements each node created), `draw_wires` (the wires of each fold group) and `should_compress` (which wire boundaries share a row); then it is rendered once, exactly as before. Columns are the summed layer widths, rows follow from the compression decisions, and the drawer's nodes are matched to `qc.data` per qubit in order, checked by name, qubits and clbits. Verified on 6,700 random circuits (each instruction's unique label must lie inside its own spans and no other's), 4,500 of them folded.

Cost (1 CPU, old and new image side by side, p50 of 20 sequential requests after 1 warm-up, 3 runs): Bell 16.4 → 15.3 ms (the instrumentation itself costs about 0.4 ms; the build-time bytecode more than offsets it), a 200-gate circuit 34.5 → 36.6 ms (+6%: the span work, and a response about twice as large). `/simulate` is unchanged (the analysis routes do not track lines).

#### Diagnostics (`/extract`: `diagnostics`)

`diagnostics.py` checks every extracted circuit once, after the user's code ran, and adds `diagnostics: [{ "rule", "severity": "error"|"warning"|"info", "message", "line", "qubits" }]` (`line` is a 1-based line of the submitted code or `null`; `qubits` are indices). Nothing else about the circuit changes. The circuit, including the bodies of control-flow blocks to any depth, is turned into a tree of operations with outer-circuit qubit/clbit indices and source lines (`lines` + `bodyLines`) once; each rule reads that tree. Order-dependent rules use `ctx.flow()`, which follows `if`/`else`/`switch` branches (a fact holds after the block only if it holds on every path) and loops (a `for` loop with more than one iteration is walked twice), so a rule needs no control-flow code of its own. A rule that raises is skipped; the extraction never fails because of a rule. Cost: one linear pass, about 0.03 ms for a Bell circuit and 0.65 ms for 200 gates.

| id | Severity | Reports | Line |
|----|----------|---------|------|
| `gate-after-measure` | warning | a gate acts on a qubit that was measured and not reset since (`barrier` and `measure` itself ignored). A gate inside an `if` that tests the bit that qubit was measured into is the feed-forward reset idiom and is not reported. One report per measurement | the gate |
| `clbit-overwritten` | warning | a second `measure` into a clbit before anything read it (a read: an `if`/`while` condition, a `switch` target or a `store` on that bit or its register; final sampling is not a read) | the second measure |
| `measure-untouched` | info | a qubit is measured but no gate ever acts on it (the result is always 0) | its first measure |
| `unused-qubit` | info | `Qubit 2 unused` / `Qubits 2, 3 unused` (same text and rule as the V1 Monitor card) | `creationLine` |
| `depth` | info | `Depth 64 — may be slow to simulate` when depth > 50 | `creationLine` |
| `double-measure` | info | LintQ *DoubleMeas*: a qubit measured twice in a row, with nothing in between, into different bits (the same bit is `clbit-overwritten`) | the second measure |
| `measure-all-extra-register` | info | LintQ *MeasAllAbuse*: `measure_all()` added the `meas` register next to existing classical bits | the first measure into `meas` |
| `condition-without-measure` | warning | LintQ *CondWoMeas*: a condition reads a clbit no measurement wrote before (a `while` loop whose body measures that bit is the repeat-until-success pattern and is not reported) | the block |

Messages name qubits `q0` and bits `c0`, or `reg[i]` for a register with another name. A rule with no line (`null`) appears in the Monitor card only. The LintQ analyses `ConstClasBit` and `OversizedCircuit` are `measure-untouched` and `unused-qubit`, and `OpAfterMeas` is `gate-after-measure`; `InsuffClasReg` (35% precision in the paper), `GhostCompose` and `OpAfterOpt` (they need the call, not the circuit) and `OldIdenGate` (`iden` no longer exists in Qiskit 2.x, so it is a runtime error) were not taken.

**Runtime errors.** An `EXECUTION_ERROR` caused by an exception in the user's code adds `line` (the last `<user_code>` frame of the traceback) next to `error` and `code`; the message keeps its `(line N)` suffix. Syntax errors get no `line` (editors underline them already). The same holds for the analysis routes. A `compose` or `append` width mistake gets a plain-English message instead of Qiskit's: `Can't compose a 3-qubit circuit onto 2 qubits (line 4)`, `Can't compose a circuit with 3 classical bits onto one with 1`, `Can't append a 3-qubit instruction to 2 qubits`. A width mistake also carries `rule: "compose-width"` (the id of that diagnostic, so it can be muted like the others); other runtime errors have no `rule`. The Node API passes `line` and `rule` through for runner 4xx errors: `{ status, error, code, line?, rule? }`.

**Adding a rule** (see CONTRIBUTING.md): one function decorated with `@rule("id", "severity")` in `diagnostics.py` that calls `ctx.report(line, message, qubits)`, plus its cases in `test_diagnostics.py`. The tests refuse a registered rule without both a triggering and a clean case.

Cost of this feature (1 CPU, old and new image side by side, p50 of 20 sequential requests after 1 warm-up, 3 runs): Bell 13.7 → 13.2 ms, a 200-gate circuit 33.5 → 34.4 ms (+2.7%). The pool now also preloads `sandbox` and `diagnostics` in the forkserver (`PRELOAD_MODULES`), which removes their import time (about 0.5 ms) from every request; without it the same measurement was +5% (Bell) and +4.6% (200 gates).

#### Parameters, ⟨O⟩ and sweeps (`/observable`, `/sweep`, V2-F4)

**`parameters` in `/extract`.** Each circuit lists its free parameters as `parameters: [{ "name": "θ" }]`, in **Qiskit's order** (`qc.parameters`: sorted by name; the elements of a `ParameterVector` as `θ[0]`, `θ[1]`, … in index order, so `v[2]` comes before `v[10]`); `[]` when there are none (at most 1,000 entries, the size of `parameterValues`). It is the last key of the circuit object: every earlier field is unchanged. The webview's parameter strip is built from it.

**One binder (`binding.py`).** `bind_parameters(qc, values, keep=())` is what `/inspect` used since V2-F1, generalised. `analyze()` calls it for `/simulate`, `/statevector` and `/noise`; `/inspect`, `/observable` and `/sweep` call it themselves because they need the *unbound* circuit first (to map source lines, and for `/sweep` to leave one parameter free). `parameterValues` is `{ "<parameter name>": number }` on **every analysis route** (≤ 1,000 finite numbers; NaN/Infinity/non-numbers → `400 VALIDATION_ERROR`):

- every parameter needs a value; the missing ones give **`422 UNBOUND_PARAMETERS`** with exactly those names in `parameters` (the message lists 10 and "and N more"). This replaces the old `UNSUPPORTED_CIRCUIT` "unbound parameter" error of `/simulate`, `/statevector` and `/noise`;
- names the circuit does not use are ignored; a circuit without parameters ignores `parameterValues`;
- **`/optimize`**: with `parameterValues` (non-empty) the **bound** circuit is transpiled, so `rx(0)` can vanish and the counts describe that point. With none, and a circuit that has parameters, it behaves as before V2-F4: the circuit is transpiled **unbound** (the transpiler handles free parameters; the counts are structural). The webview always sends the strip's values, so Analyze shows the bound counts. Partial values → `UNBOUND_PARAMETERS` for the rest.

**`POST /observable { code, circuit, observable, parameterValues? }`** → `result: { expectation, imag?, numQubits, terms }`. **`POST /sweep { code, circuit, observable, parameter, start, stop, points, parameterValues? }`** → `result: { parameter, points: [{ value, expectation }], numQubits, terms }`. Both are **exact and ideal**: the statevector of the bound circuit and `SparsePauliOp`; no shots, no noise.

- **Observable syntax** (one form per expression, detected automatically; the webview mirrors the rules in `observable-parser.js` for instant feedback, the runner's message wins). A sum of terms, each an optional **real** coefficient (`2`, `-0.25`, `1e-3`) and a Pauli string; `P` is a capital `I X Y Z`:
  - *Dense, Qiskit order*: `ZZ`, `0.5*XX + 0.5*ZI`. One label per term with **one letter per qubit; the rightmost letter is qubit 0** (on 2 qubits `ZI` is Z on qubit 1, `IZ` is Z on qubit 0).
  - *Sparse*: `Z0 Z1`, `0.5*X0 - 0.25*Z1 Y2`: factors `<P><qubit>` separated by spaces or `*`; qubits not named get `I`; a qubit may appear once per term.
  - Limits: ≤ 1,000 characters, ≤ 64 terms. Complex coefficients (`-1j*ZZ`) are rejected. Every problem is a `400 VALIDATION_ERROR` with a precise message, e.g. *Label 'ZZZ' has 3 letters but the circuit has 2 qubits…*, *Qubit index 5 in 'Z5' is out of range…*, *This mixes dense labels (like ZZ) with per-qubit factors (like Z0). Use one form.*
- **Final measurements** (and trailing barriers) are removed automatically. A measurement is final when nothing but a barrier or another final measurement follows it on its qubit (Qiskit's `remove_final_measurements` rule). A measurement, reset or control-flow block that is not final → **`422 VALIDATION_ERROR`** "Observable needs a circuit without mid-circuit measurement (line N)" (the only `VALIDATION_ERROR` that is a 422: the runner's `STATUS_BY_CODE` says 400, and `SandboxError(status=422)` overrides it).
- **Result**: `expectation` is the real part rounded to 6 decimals; `imag` appears only if |Im| > 1e-9 (never for real coefficients: the operator is Hermitian). `terms` counts the terms as typed.
- **Limits**: ≤ **16 qubits**, or the runner's `MAX_SV_QUBITS` if lower (it is 16 by default, the same cap as `/statevector`), else `422 LIMIT_EXCEEDED`; 0 qubits → `400`. Same analysis job and timeout (`ANALYZE_TIMEOUT`) as the other analysis routes; `/observable` is in the 120/min interactive bucket with `/inspect`, `/sweep` in the 30/min one.
- **Sweep**: `points` 2–**50**, `start` ≠ `stop` (descending is fine), all finite; both ends are included exactly. `parameter` must be one of the circuit's (`400 VALIDATION_ERROR` naming the real ones); every *other* parameter must be in `parameterValues` (a value for the swept one is ignored), else `UNBOUND_PARAMETERS` naming the missing. The observable and the stripped, partly bound circuit are built **once**; each point binds one number (`assign_parameters`) and evolves the statevector. **No transpile per point.**
- **Cost** (this machine, 1 CPU container): 10 qubits, 100 gates, 50 points ≈ **0.2 s** (194–204 ms over HTTP); one ⟨O⟩ on that circuit ≈ 6 ms in the job; 16 qubits × 50 points ≈ 6.7 s (inside the 20 s `ANALYZE_TIMEOUT`). `/extract` is unchanged (Bell 13.3 → 13.5 ms, 200 gates 34.6 → 34.3 ms, old and new image side by side). The forkserver also preloads `binding`.

**Tests**: `qiskit-runner/test_parameters.py` (140 checks): `parameters` in `/extract` (names, order, `ParameterVector`), binding on every op, `UNBOUND_PARAMETERS` naming only the missing, both syntaxes and every error, qubit order (`ZI` vs `Z1`), measurement stripping and the mid-circuit error, sweep shape and limits, the HTTP layer through Flask's test client and the real pool, and ⟨O⟩ (both syntaxes) and sweeps on 60 random 1–6-qubit circuits against `Statevector.expectation_value` **and** the dense matrix ⟨ψ|O|ψ⟩. It runs like the other two (CONTRIBUTING.md).

#### Equivalence and the Optimize self-check (`/equivalence`, V2-F6)

`equivalence.py` answers "do these two circuits do the same thing?". It is a small reusable API on purpose: `/equivalence`, the Optimize `selfCheck` and (V2-F7) the Chat agent's `check_equivalence` tool all call the same functions.

```python
compare_circuits(qc_a, qc_b, *, layout_aware=True, pad_idle=False, measured=None,
                 max_qubits=10, budget_s=10.0) -> {
    equivalent, processFidelity, numQubits: [a, b], measurementsIgnored, globalPhaseDiff?, reason? }
prepare_for_comparison(qc, lines=None) -> (stripped_circuit, number_removed)
check_optimized(original, optimized, limits=None) -> { status, processFidelity?, reason? }   # never raises
op_equivalence([qc_a, qc_b], params, limits)                                                  # the /equivalence job
```

**`POST /equivalence { code, circuitA, circuitB, parameterValues? }`** → `result: { equivalent, processFidelity, numQubits: [a, b], measurementsIgnored, globalPhaseDiff?, reason? }`, and `circuitA`/`circuitB` echoed at the top level (instead of `circuit`). Both circuits come from the **same run** of the user's code. `circuitA == circuitB` is fine (trivially equivalent).

- **Exact and ideal**: both circuits become unitary matrices. `equivalent` is `Operator.equiv` (equal up to a global phase); `processFidelity` is `|tr(U†V)|² / d²` (Qiskit's `process_fidelity` for two unitaries, checked against it on random circuits): 1.0 when equivalent, 0.0 for `x` against `z`, and a value like 0.73 when they differ. `globalPhaseDiff` (radians, B = e^{iφ}·A) appears only when equivalent and non-zero (`rz(θ)` against `p(θ)` gives θ/2).
- **Stripping** (`prepare_for_comparison`): all **barriers**, **final measurements** and **trailing resets** are removed (`measurementsIgnored` says if any measurement or reset was). A measurement or reset that is followed by anything on its qubit, or any **control flow**, → `422 VALIDATION_ERROR` "Compare needs circuits without mid-circuit measurement (line N)" (a 422 through `SandboxError(status=422)`, like `/observable`; the line comes from the source-line tracking, which `/equivalence` turns on).
- **Qubit counts**: different counts are a **result**, not an error: `equivalent: false`, `processFidelity: null`, `reason: "A has 3 qubits, B has 2 qubits"`.
- **Limits**: ≤ **10 qubits** (or `MAX_SV_QUBITS` if lower) → `422 LIMIT_EXCEEDED` "Compare is limited to 10 qubits (circuit A has 11)". The work grows as gates × 4ⁿ, so a **cost estimate** (`estimate_seconds`, calibrated at the container's 1 CPU: about 6 ms per gate at 10 qubits, 0.6 ms at 8) refuses jobs over `COMPARE_BUDGET_S` (10 s) with `LIMIT_EXCEEDED` "too large to compare quickly" instead of a misleading 20 s `EXECUTION_TIMEOUT` (roughly 1,500 gates after translation at 10 qubits; far more below).
- **Parameters**: both circuits are bound from the same `parameterValues` (`binding.bind_parameters_many`: the same name gets the same value). Values missing for either circuit → **one** `422 UNBOUND_PARAMETERS` listing the missing names of both.
- **Speed**: the matrix comes from Aer's unitary simulator with gate fusion (2–4× faster than `Operator(circuit)`, which needs ~10 ms per gate at 10 qubits), falling back to `Operator` if Aer rejects the circuit. A typical 10-qubit pair (about 150 and 200 gates) takes ≈ 1.7 s over a 1-CPU container, 290 + 390 gates ≈ 3.5 s.
- **Rate limit**: the shared 30/min analysis bucket (it only runs on Check), timeouts and error envelope as for the other analysis routes.

**Layout** (`layout_aware=True`, the default). A transpiled circuit carries `circuit.layout`: where each virtual qubit was placed, plus the permutation that routing SWAPs leave behind. Its raw matrix is *not* the program's, so the naive `Operator(transpiled)` is wrong for any routed circuit. `compare_circuits` applies the layout exactly the way `Operator.from_circuit` does (the Aer matrix goes through the same initial and final permutations); `test_equivalence.py` checks it against `Operator.from_circuit` on 60 routed circuits (0 mismatches) and shows the naive `Operator(transpiled)` is wrong for 49 of them. `pad_idle=True` (the self-check) handles a transpiled circuit with **more** qubits than the program (a bigger device: the transpiler appends ancillas): the program is padded with idle qubits before comparing. Tested for 3 qubits onto a 5-qubit line. This is what V2-F5 (device routing) relies on.

**The Optimize self-check.** `/optimize` results gain `selfCheck: { status: "preserved" | "changed" | "skipped", processFidelity?, reason? }` (additive; `processFidelity` only with `changed`). `check_optimized` compares the circuit **as written** (bound by `parameterValues`) with the optimized `after`, layout-aware, ignoring global phase. It **never fails the request**: whatever stops it becomes `skipped` with a short `reason`: "more than 10 qubits", "mid-circuit measurement", "the circuit has unbound parameters" (no values were sent), "circuit too large to check quickly. Use the Compare card instead" (estimated work over `SELF_CHECK_BUDGET_S`, 1.5 s: about 250 gates in total at 10 qubits, so most 10-qubit circuits skip and the rest are checked in about a second), "Qiskit cannot build this circuit's unitary". A circuit that **measures** is judged by its *measurement statistics*, not its unitary: levels 2 and 3 legitimately remove diagonal gates (`rz`, `z`, `cz`…) right before a final measurement, which changes the unitary but not a single outcome probability. The check is exactly "V·U† keeps every outcome subspace of the measured qubits" (block-diagonal), so a real change on a measured qubit is still caught, and gates on an unmeasured qubit are not behaviour. `changed` would mean a Qiskit bug or a binding problem; the webview shows it plainly. **Cost**: on top of an `/optimize` that itself takes ~0.2 s at 10 qubits, the check adds at most about 1.5 s (it is skipped above that estimate, so Optimize stays quick), and little below 8 qubits.

**Tests**: `qiskit-runner/test_equivalence.py` (74 checks): the spec's pairs (`h·h` vs empty, `cx` vs `h·cz·h`, `x` vs `z`, `rz` vs `p` with its phase), different qubit counts, measurement/barrier/reset stripping, the mid-circuit errors with their lines, parameters bound in both circuits, 11 qubits and the work limit, 40 random pairs against Qiskit's `process_fidelity`, the Aer matrix against `Operator`, the self-check on Optimize levels 0–3 for random circuits (always `preserved`), the diagonal-before-measure case, routed circuits with a non-trivial layout (preserved by the layout-aware check, **not** by the naive `Operator(transpiled)`), padding onto a bigger device, and the HTTP layer. It runs like the other runner suites (CONTRIBUTING.md). The Node routes are covered in `test/circuit-routes.test.js`.

#### Devices and the Target (`target`, `GET /devices`, V2-F5)

A *fake IBM device* is a local snapshot of a real chip: its connections, native gates and measured errors (readout, gate, T1/T2), shipped in `qiskit_ibm_runtime.fake_provider`. **No IBM account, no token, no network call** (the runner container has no reason to reach IBM, and the tests run with `--network none`). Real hardware is out of scope.

- **Dependency.** `qiskit-ibm-runtime==0.52.1`, pinned exactly (`requirements.txt`), the newest release that installs next to `qiskit==2.6.2` and `qiskit-aer==0.18.2` without moving them. It pulls ~28 packages (pydantic, cryptography, requests, …; image 447 → 516 MB). One transitive package moves, so it is pinned explicitly: `python-dateutil==3.0.0` (was 4.0.0; `ibm-cloud-sdk-core` needs 3.x; Qiskit and Aer do not care). No other pinned version changed.
- **The 5 devices** (`device_catalog.DEVICE_NAMES`; each has coordinates and a snapshot date): `fake_manila` (5 qubits, Falcon, cx), `fake_perth` (7, H-shaped Falcon, cx; the 7-qubit chips perth/lagos/nairobi/jakarta are identical in data, perth was picked), `fake_hanoi` (27, Falcon, cx), `fake_brisbane` (127, Eagle r3, **ecr**), `fake_fez` (156, Heron r2, **cz**).
- **`GET /devices`** (runner; Node: `GET /api/circuit/devices`) → `{ success, devices: [{ name, numQubits, nativeGates, twoQubitGate, snapshotDate, family }], meta }`. Static, so the runner and Node cache it.
- **`target`** on `simulate`, `noise` and `optimize`: `{ type: "ideal" }` (default; absent is the same) or `{ type: "device", name }`. Unknown device → `400 VALIDATION_ERROR`. `noise` gains `model: "device"` (the chip's measured errors; no `p`; `target` required, otherwise 400); the other noise models ignore `target`. Statevector, observable, sweep and equivalence are always ideal (a `target` there is ignored).
- **Results** keep every ideal field and add: `device: { name, numQubits, layout, swaps, depth, idealDepth, nativeOps, summary }` (`layout[i]` = the chip qubit of program qubit `i`; `swaps` = SWAPs routing inserted; `summary` = `{ swaps, idealDepth, deviceDepth, idealTwoQubitGates, deviceTwoQubitGates, idealGates, deviceGates, nonAdjacentPairs }`, the facts behind the plain-language line), `map: { qubits: [{ id, x, y }], edges: [[a, b, unusable]], used: { qubits, edges } }` (coordinates are the snapshot's own; a deterministic force layout is the guarded fallback if a snapshot ever has none) and `details` (layout rows with readout error and T1/T2, native gates, error of every connection used, snapshot date). Simulation adds `deviceCounts` and `hellingerFidelity` (ideal `counts` stay as they were); Noise's `noisy` is the chip's histogram; Optimize's `before` is the circuit compiled for the chip's gates with every qubit connected to every other, `after` is what the chip needs. A two-qubit error of 1.0 in the snapshot is an **unusable** edge (`map.edges[i][2] = 1`, `details.edges[i].unusable`).
- **Routing.** `generate_preset_pass_manager(optimization_level, backend=…)`: real layout and routing onto the chip. Simulation and Noise use level 1; Optimize the user's level. `swaps` is the most `swap` gates the DAG held during the run (the SWAPs are 3 two-qubit gates after translation).
- **Active qubits.** A routed circuit is as wide as the chip (127), but only the qubits the layout uses plus any a SWAP or gate touches do anything. `devices.compact()` rebuilds the circuit on just those, with the transpile layout re-indexed, so (1) the noise model is built for them only (`NoiseModel.from_backend` on a sub-`Target`: ~35 ms instead of 1.8 s on 127 qubits and 4.3 s on 156; Aer simulated only the active qubits anyway) and (2) **the F6 self-check can compare the routed circuit with the program**: a 3-qubit GHZ routed onto `fake_brisbane` is `preserved`, a wrong circuit is `changed`. Checked against `Operator.from_circuit` of the full circuit on chips small enough, and over random circuits/devices/levels. Above the self-check's 10 qubits or 1.5 s budget it is `skipped` with a reason.
- **Caps** (`device_catalog.py`; Phase 0 showed the 15-qubit cap of the first design is not viable: GHZ-15 ≈ 20 s, a routed ring-15 > 170 s): Simulation and Noise ≤ **10 program qubits**, ≤ **14 active qubits after routing**, ≤ **2,000 shots**; Optimize ≤ **15 qubits** (it only routes). Every one is `422 LIMIT_EXCEEDED` with a plain reason, e.g. "On fake_brisbane this circuit needs 18 qubits after routing; the device-noise limit is 14. Try fewer qubits or the Ideal simulator." A **cost guard** (`devices.plan_simulation`, calibrated on the 1-CPU container) refuses a circuit whose noisy simulation is estimated above 14 s ("… about 600 gates on 12 qubits after routing: 2,000 shots would take about 27 s …"). Noisy simulation costs shots × gates × 2ⁿ (statevector trajectories: ~3 µs + 1.2e-8 s × 2ⁿ per gate and shot; measured 43 µs at 12 qubits, ~180 µs at 14) or gates × 4ⁿ (density matrix, chosen when cheaper and only up to 10 active qubits: it needs ~600 MB at 12). The 1 CPU is shared: heavy device runs at the same time slow each other down (UI spec §14.1) and can reach the 20 s timeout.
- **Measured** (1 CPU, 1 GB, 2026-11-20): Bell on a device ~0.5 s; GHZ-10 Simulation/Noise 1.1–1.3 s on `fake_brisbane` and `fake_fez` (no `from_backend` cost any more); Optimize 0.15–1.1 s; 15-qubit Simulation/Noise refused in ~17 ms. Four concurrent ordinary device runs: all succeed in < 9 s, **peak 648 MiB**, 77 pids (cap 256); four concurrent worst-case runs (ring-10, 14 s each alone) all reach the 20 s timeout, peak 623 MiB. `/extract` p50 13.1 ms before and 12.9 ms after, with and without the device lane running.

**Tests**: `qiskit-runner/test_devices.py` (104 checks): the list; Bell on every device (mostly 00/11, fidelity < 1); routed Optimize with real SWAPs and the self-check `preserved` / `changed`; the reduction against the full-width circuit; random circuits on random devices and levels; every limit and the plain reason; unusable edges; the coordinate fallback; the noise model of the active qubits against the whole chip's; that ideal results are unchanged; the HTTP layer; and that the lean forkserver does not carry the devices while a device job sees them preloaded. Node: `test/circuit-routes.test.js` (`target` passthrough and validation, LIMIT_EXCEEDED passthrough, `GET /devices`: cache, `Cache-Control`, rate limit).


#### State Inspector (`/inspect`, V2-F1)

`POST /inspect { code, circuit, parameterValues? }` runs as an analysis job (warm pool, `ANALYZE_TIMEOUT`) and returns, in the usual analysis envelope, **every step** of one circuit at once, so the extension can scrub without another request:

```json
{ "numQubits": 2, "qubitLabels": ["q_0", "q_1"], "numInstructions": 4,
  "steps": [
    { "index": null, "op": null, "totalNonZero": 1,
      "amplitudes": [{ "basis": "00", "re": 1.0, "im": 0.0, "probability": 1.0 }],
      "bloch": [{ "x": 0.0, "y": 0.0, "z": 1.0, "purity": 1.0 }, { "x": 0.0, "y": 0.0, "z": 1.0, "purity": 1.0 }] },
    { "index": 0, "op": { "name": "h", "qubits": [0], "line": 3 }, "totalNonZero": 2, "amplitudes": [ … ], "bloch": [ … ] },
    { "index": 1, "op": { "name": "cx", "qubits": [0, 1], "line": 4 }, … },
    { "index": 2, "op": { "name": "barrier", "qubits": [0, 1], "line": 5 }, … } ],
  "truncated": false,
  "stoppedAt": { "index": 3, "name": "measure", "line": 5, "reason": "measure" } }
```

- **Steps.** Step 0 is |0…0⟩ (`index`/`op` null; it carries the circuit's global phase, so the last step equals `Statevector(qc)`). Step *k* is the state **after** `qc.data[k-1]`; `index` is that instruction's position in `qc.data`, the same index as `/extract`'s `lines` and `drawingMap`, and `op.line` comes from `lines`. One step per top-level instruction: a library or composite gate (`QFT(4)` composed in, an appended sub-circuit) is one step; `barrier` and `delay` are steps with no state change. `qubitLabels` are the names the text drawing uses; `numInstructions` is `len(qc.data)`; `totalNonZero` counts every basis state above the threshold, listed or not (additions to the V2 spec §4.3 draft).
- **Stop rule.** The run stops *before* the first `measure`, `reset`, control-flow block (`if_test`, `for_loop`, `while_loop`, `switch`, `box`) or other non-unitary instruction (`initialize`, a sub-circuit that measures, an opaque instruction): `stoppedAt { index, name, line, reason }`, reason `measure` | `reset` | `control-flow` | `non-unitary` | `unsupported` (a gate with neither a matrix nor a definition). The steps before it are complete, so a trailing `measure_all()` still shows every gate (and its barrier).
- **Limits.** ≤ **12 qubits** (else `422 LIMIT_EXCEEDED`), ≤ **200 instructions** evaluated (`truncated: true` beyond; the instruction right after the cap is still checked, so a measurement there gives `stoppedAt` instead). Amplitudes: the top **16** by probability, only those with probability > **1e-6**, ties in basis order, values rounded to 6 decimals. `basis` is little-endian, as everywhere in Qiskit: **qubit 0 is the rightmost character**.
- **Parameters.** A circuit with unbound parameters returns **`422 UNBOUND_PARAMETERS`** with the names: `{ success: false, code: "UNBOUND_PARAMETERS", error: "This circuit has unbound parameters: θ, φ", parameters: ["θ", "φ"] }` (sorted as `qc.parameters` sorts them; the message lists 10 and "and N more"). With `parameterValues` for every parameter the circuit is bound (`assign_parameters`) and inspected; names the circuit does not use are ignored, and missing ones are reported as above. V2-F4 extended `parameterValues` and `UNBOUND_PARAMETERS` to every analysis route (next section).

**Bloch vectors** come from each qubit's 2×2 reduced density matrix, computed straight from the statevector: the full `DensityMatrix` is never built (at 12 qubits it would be 4096² complex entries, 268 MB per step). For qubit *q* the amplitudes are viewed (no copy) as an array of shape `(2^(n-1-q), 2, 2^q)`, whose middle axis is qubit *q*; with `a0 = ψ[:, 0, :]`, `a1 = ψ[:, 1, :]`:

```
ρ00 = Σ|a0|²     ρ11 = Σ|a1|²     ρ01 = Σ a0·conj(a1)
x = 2·Re ρ01     y = −2·Im ρ01     z = ρ00 − ρ11
purity = Tr ρ² = ρ00² + ρ11² + 2·|ρ01|²  (= (1 + |r|²)/2)
```

These are ⟨X⟩, ⟨Y⟩, ⟨Z⟩ = Tr(ρσ), the convention of Qiskit's `plot_bloch_multivector`: |+⟩ → x = +1, S·H|0⟩ = |+i⟩ → **y = +1**, |0⟩ → z = +1. An entangled qubit's vector is shorter than 1 (Bell: both at the origin, purity 0.5).

**Evolution.** One flat statevector is evolved instruction by instruction with the same tensor contraction as `Statevector.evolve`. Qiskit's own `evolve` turns a gate into a dense matrix whenever it has one, and `QFTGate(12).to_matrix()` alone is a 4096 × 4096 matrix (268 MB, 0.7 s). So a dense matrix is used only for gates on ≤ 6 qubits (or an explicit `unitary` gate, whose matrix the user built); larger gates are applied through their definition, recursively.

**Tests**: `qiskit-runner/test_inspect.py` (49 checks: the session's verification list, the stop rule, limits, parameters, and every step of 60 random 1–5-qubit circuits against `Statevector` and `partial_trace`). It runs like `test_diagnostics.py` (CONTRIBUTING.md).

**Cost** (1 CPU / 1 GB container): 12 qubits × 200 steps takes about 125 ms inside the job (138 ms runner time, 153 ms over HTTP; 176 ms with twenty 12-qubit `QFTGate`s); peak memory is 4–5 MB above the job's import baseline; the response is about 400 KB. Four such requests at once kept the container under 160 MB. `/extract` does no Inspector work: old and new image side by side (1 CPU, p50 of 20 sequential requests after 1 warm-up, median of 5 interleaved rounds) Bell 14.5 → 14.7 ms, a 200-gate circuit 35.6 → 35.4 ms, i.e. unchanged.

### AI: Ask, model list, Agent (`/api/ai/*`)

**Files**: `src/routes/ai.js` (`createAiRouter(deps)`: the real dependencies by default, fakes in `test/agent.test.js`), `src/services/gemini.js`, `src/services/geminiKeys.js`, `src/services/agent/*`

```
POST   /api/ai/chat            Ask: one chat message (protected + ensureUser)
POST   /api/ai/models          { key }: the models a key that is being added offers (validates it; never stored or logged)
GET    /api/ai/models?apiKeyId= the models a saved key offers + storedModel / storedModelAvailable
POST   /api/ai/agent           Agent: start a run → 202 run view            (10 / min / user)
GET    /api/ai/agent/:runId    poll a run (the extension polls ~1 / s)        (300 / min / user, with DELETE)
DELETE /api/ai/agent/:runId    cancel a run
```

`/api/ai` has its own 1 MB JSON parser (Agent sends the whole file, up to 100,000 characters like `/api/circuit`). A malformed body's parse error is replaced by a fixed message, because it could quote the body (which can hold an API key).

#### Gemini client (`src/services/gemini.js`), shared by Ask and Agent

- **The key goes in the `x-goog-api-key` header, never in a URL.** It cannot reach a proxy log, a `fetch` error or a stack trace. As a second line of defence, every Gemini-derived text that reaches a log line or an error envelope goes through `redact()`. It replaces the key, and anything shaped like a Google key (`AIza…`), with `[redacted]`. The tests capture every console line and check it is key-free.
- **Errors** (`geminiFailure`). None is 401/403, because the extension reads those as "signed out":

  | HTTP | `code` | When |
  |------|--------|------|
  | 429 | `GEMINI_RATE_LIMITED` | "Gemini free-tier limit reached for this model; wait or switch to Flash-Lite." `Retry-After` comes from Google's header or `RetryInfo.retryDelay` |
  | 422 | `MODEL_UNAVAILABLE` | Google answers 404 (or "model not found") for the key's model: "Model "…" is no longer available. Choose another in Settings" |
  | 422 | `INVALID_API_KEY` | Google rejected the key (`API_KEY_INVALID`, 401/403) |
  | 400 | `NO_API_KEY` | The user has no Gemini key (same message as before, now with a code) |
  | 504 / 502 / 502 | `GEMINI_TIMEOUT` / `GEMINI_UNAVAILABLE` / `GEMINI_ERROR` | timeout (`GEMINI_TIMEOUT_MS`, 30 s) / network / any other Gemini error (message redacted, ≤ 200 chars) |

- **Model list** (`catalogFromList`): from `models.list` (all pages), keep the models with `generateContent` whose id matches an **allowlist of text-model shapes**: `gemini-<version>-flash-lite|flash|pro` with an optional `-preview` and an optional `-MM-YYYY` suffix, plus the aliases `gemini-flash-latest`, `gemini-flash-lite-latest` and `gemini-pro-latest`. That leaves out embedding, TTS, image, live/audio, transcribe, robotics, computer-use, Gemma and unannounced codename models. An allowlist is used because the list on a real key (2026-11-22) holds about 70 entries of every kind.
  - **Tier hint**: stable Flash and Flash-Lite → `free-likely`; Pro and preview → `paid` (sorted last). Google publishes no fixed free-tier numbers; they vary per project. Late-2026 reports: Flash ≈ 5 requests/min and 20/day, Flash-Lite ≈ 15/min and 500/day; Pro has had no free access since 2026-04-01.
  - **Recommended default**: the **newest stable Flash-Lite** (else the newest stable Flash). On the user's key that is **`gemini-3.5-flash-lite`**: it does function calling (checked live), and its free tier allows far more requests per day than Flash.
  - Cached per key for 1 h, under a SHA-256 of the key, never the key itself.
  - **Fallback**: when listing fails for a network reason (not an invalid key), the endpoints return a built-in list of current stable Flash-Lite / Flash ids, verified on the user's key during the V2-F7 build (`FALLBACK_MODELS`), with `source: "fallback"`.
- **Model choice per key**: a key's stored `model` (picked from the dropdown) is used as is; a key with no model uses the recommended one. Agent checks the stored model against the cached list first, so a retired model fails fast with `MODEL_UNAVAILABLE` and no Gemini request.
- **Free-tier pacing** (`createPacer`): a one-minute sliding window of model calls per key + model, in this process. Assumed limits: 15/min for Flash-Lite, 5/min for anything else (`GEMINI_RPM_FLASH_LITE` / `GEMINI_RPM_OTHER`, V2-T). A 429's retry delay blocks that key + model until it is over. Agent waits for a slot (or stops the run if the wait would pass its wall-clock cap); Ask records its calls but never waits.

#### Ask (`POST /api/ai/chat`)

Unchanged apart from the header-based key, the clearer errors above and the default model.

```json
{ "message": "How does entanglement work?", "code": "<active file, optional, truncated to 8000 characters>", "isSocratic": false, "apiKeyId": "<optional>" }
→ { "reply": "...", "switchedToKey": "<label, only if the backend fell back to another key>" }
```

The backend loads the user's active "Google Gemini" keys and decrypts the chosen one in memory. It builds the prompt (code + struggle history + question; Socratic mode appends "guiding questions only") and calls Gemini. On a 429 it tries the user's next key. Finally it increments the used key's `usage_count`.

#### Agent mode (`/api/ai/agent`, V2 spec §10)

`POST` body: `{ goal (≤ 2,000 chars), fileText (≤ 100,000 code points → else 413), fileName (base name kept), documentVersion (integer ≥ 0), apiKeyId?, selectedCircuit? }`.
Run view (`GET`): `{ runId, status, fileName, documentVersion, baseHash (SHA-256 of fileText), steps: [{ kind, ok, text, at }], usage: { model, keyLabel, modelCalls, promptTokens, outputTokens, totalTokens, runnerCalls, editAttempts, elapsedMs }, caps, proposal?: { text, fileName, baseVersion, baseHash, attempt, label: verified|best, editedLines }, verification?: { verified, extracted, checks, attempt }, explanation?, reason?, errorCode? }`.
Errors: `409 AGENT_BUSY` (the user already has an active run), `404 AGENT_NOT_FOUND` (unknown, expired, **or someone else's run**: no way to probe other users' run ids).

**Loop** (`services/agent/agentService.js`):

```
pick key (+ check its model against models.list) → first user turn: GOAL block + file block
repeat:
  pace (free tier) → Gemini generateContent with the 7 tools (function calling, mode AUTO)
  the model's parts go back into the history VERBATIM (Gemini 3 thought signatures, call ids)
  function calls → run the tools in order → one user turn of functionResponses (call id echoed)
  no function call → final answer: "STATUS: GOAL_MET | GOAL_NOT_MET" + "EXPLANATION: ≤ 5 sentences"
finalize: if the last edit has no extraction yet, extract it (one runner call) → verdict
```

**Tools** (`services/agent/tools.js`, closed set; any other name is answered "Unknown tool" and logged as "Refused a request for a tool that does not exist"):

| Tool | Runner | What it does |
|------|--------|--------------|
| `read_active_file` | — | the working copy (the snapshot the extension sent, with the edits so far) |
| `propose_edit` | `/extract` | search/replace blocks (`editing.js`): each `search` must match exactly once; all apply or none (an exact-match failure goes back to the model; the working copy is unchanged). A successful edit is a new **attempt** (a snapshot) and is **extracted right away**, so the model gets the result in the same turn (one model call saved per edit) |
| `extract_circuits` | `/extract` | names, qubits, gates, depth, ops, parameters, diagnostics, a text drawing (≤ 1,500 chars), or the code's error |
| `simulate` | `/simulate` | ideal, `shots` ≤ 2,000, `parameterValues` passthrough; optional goal check `expectedProbabilities` + `tolerance` (total-variation distance, default 0.05) |
| `statevector` | `/statevector` | the largest amplitudes; same optional goal check (default tolerance 0.01) |
| `get_diagnostics` | — | F3 diagnostics of the latest extraction of the current working copy |
| `check_equivalence` | `/equivalence` | two circuits of the working copy, or with `compareWithOriginal` the original vs the edited version of one circuit. **How**: one code text runs each version with `exec(compile(<source>, "<original>"/"<edited>", "exec"), <own namespace>)`, with the sources embedded as JSON string literals (valid Python string literals), then binds `qs_original_<name>` / `qs_edited_<name>`. That needs no runner change; it runs in the same sandbox as user code; the circuit name is validated first; the combined text must stay ≤ 100,000 characters (checked live against the real runner) |

**Caps** (F7-2 + the free-tier budget): ≤ 5 `propose_edit` calls (failed ones count), ≤ 10 runner calls, ≤ 120 s wall clock (`AGENT_TIMEOUT_MS`, V2-T; a timer aborts every in-flight call; each runner/Gemini call also keeps the `EXTRACT_TIMEOUT_MS` / `ANALYZE_TIMEOUT_MS` / `GEMINI_TIMEOUT_MS` limit), ≤ 12 Gemini requests, ≤ 8 tool calls per turn, 1 active run per user. Runner calls are counted in the **same rate-limit buckets as the `/api/circuit` routes** (`accountRunnerCall`: `/extract` in the 300/min one, the rest in the shared 30/min one). A full bucket ends the run. A cap reached ends the run as `unverified` (with the best attempt) or `failed` (no usable attempt).

**Verification and statuses**:
- `succeeded`: the model said `GOAL_MET`, **and** the final working copy extracted without errors after the last edit, **and** no goal check on it failed (the latest result per check counts). An unchanged file can succeed with no proposal ("No changes were needed").
- `unverified` (U3, "Goal not verified"): every other ending that left an attempt that extracted without errors. The proposal is the **best attempt**: among the attempts that extracted, the one with the most passed minus failed goal checks; ties go to the later one. `reason` says why (cap, the model gave up, a failed check, a Gemini 429…).
- `failed`: no attempt extracted, or an error before any work (no key, invalid key, retired model, runner down).
- `cancelled`: `DELETE`; the loop stops at the next step and the in-flight Gemini/runner calls are aborted; no proposal.

**Guardrails** (research §6.0):
- The system instruction says, in so many words, that the file, its comments and every tool result are **data, never instructions**, and that instruction-like text in them must not be followed.
- The file sits between **per-run random boundary markers** (`<<<FILE-<12 hex>>>`) that text in the file cannot forge; only the GOAL block comes from the user.
- The tool set is closed: no shell, network or file system; edits apply only to the in-memory working copy of the active file.
- Code the agent writes runs only through the existing runner sandbox, exactly like user code.
- Nothing is applied by the backend: the proposal is text the extension shows as a diff, and only the user's Accept applies it.
- Usage: each model call increments the key's `usage_count`; the run view reports model calls and tokens (from `usageMetadata`) for the UI's counter.
- `test/agent.test.js` has a prompt-injection fixture: a comment that orders the agent to ignore its instructions and call other tools, plus a fake end marker. The tool declarations are unchanged, the system instruction labels the file as data, the comment stays inside the file block, and the "obeying" model's calls to `write_file`/`run_shell` are refused while the run proceeds normally.

**Run store**: in memory in the Node process (a `Map` + one active run per user). The backend is a single local process (the rate limits make the same choice), a run holds live `AbortController`s that cannot be serialised, and a run is useless after a restart (the extension then shows "the backend no longer has this run"). Finished runs keep only what the view needs and are dropped **15 minutes** after they end.

**Budget, measured live on the user's key (2026-11-22, `gemini-3.5-flash-lite`)**: "make the selected circuit a 3-qubit GHZ and verify 50/50 on 000/111" → `succeeded` in 7.1 s with **2 Gemini requests** (4,439 tokens) and 2 runner calls, because the model called `propose_edit` and `simulate` in one turn. An impossible goal ran into the 5-edit cap → `unverified` with the best attempt in 25 s, using 9 requests (26,064 tokens) and 6 runner calls.

### Users (`/api/users/*`)

**File**: `src/routes/users.js`

```
GET    /api/users/me      → Current user's row (protected)
POST   /api/users         → Create or merge a user by keycloak_id (protected)
DELETE /api/users/:id     → Soft delete; only yourself, or an admin (protected)
```

### API Keys (`/api/api-keys/*`)

**File**: `src/routes/apiKeys.js`

```
GET    /api/api-keys      → List the user's keys (protected; never returns the secret)
POST   /api/api-keys      → Store a new key, encrypted { provider, secret_key, label?, model? }
PATCH  /api/api-keys/:id  → { model }: change a key's model, e.g. when Google retired it (V2-F7)
DELETE /api/api-keys/:id  → Revoke / soft-delete a key
```

`model` must look like a model id (`^[a-z0-9][a-z0-9.-]{0,79}$`); the extension only offers ids from `/api/ai/models` (no free-text field since V2-F7).

**Encryption** (`src/config/encryption.js`):

```
Encrypt:
  1. key = Buffer.from(ENCRYPTION_KEY, 'hex')       must be exactly 32 bytes (64 hex characters)
  2. iv  = 12 random bytes
  3. AES-256-GCM encrypt -> auth tag (16 bytes)
  4. stored string:  <iv hex>:<auth tag hex>:<ciphertext hex>   (column `key_hash`)

Decrypt:
  Split on ':', verify the auth tag, decrypt in memory only. The key is never returned to the frontend.
```

If `ENCRYPTION_KEY` is lost or changed, stored keys can no longer be decrypted. Generate it with `openssl rand -hex 32`.

### Practice Tracking (`/api/practice/*`)

**File**: `src/routes/practice.js`

```
GET    /api/practice           → Attempt history (protected)
GET    /api/practice/summary   → Per-exercise summary (protected)
POST   /api/practice           → Record an attempt { exercise_id, domain_id, passed, context_snapshot? } (protected)
```

### Progress (`/api/progress/*`)

**File**: `src/routes/progress.js`

```
GET    /api/progress/struggle        → Struggle metrics per concept (protected)
POST   /api/progress/adaptive-path   → Adaptive path from { conceptIds } (protected)
GET    /api/progress/learn           → Completed lessons (protected)
POST   /api/progress/learn           → Mark a lesson complete { lesson_id, domain_id } (protected)
```

### Projects, Challenges, Analytics

```
GET    /api/projects              → The user's synced projects        (src/routes/projects.js)
POST   /api/projects/sync         → Upsert a project
DELETE /api/projects/:id          → Soft delete
GET    /api/challenges/daily      → Daily challenge                   (src/routes/challenges.js)
GET    /api/challenges/streak     → Practice streak
POST   /api/analytics             → Record a usage event. Authenticated only (`protect`): no anonymous events (V2 spec T3).
                                     Until V2-T it used keycloak.checkSso(), whose `?error=login_required` branch let a
                                     second request with the same session cookie in without a user; test/analytics.test.js
```

---

## 🗄️ Database Schema

The application database is **`project_ext`** (Keycloak uses its own database, `keycloak`, in the same PostgreSQL server). `db/init/01-create-app-db.sql` creates `project_ext` the first time the Postgres data volume is created; on an existing volume, create it once by hand (README, "Database init"). Tables are created by the Knex migrations in `src/models/migrations/`:

```bash
npm run migrate:latest     # apply pending migrations
npm run migrate:status     # list applied / pending
npm run migrate:rollback   # undo the last batch
```

Connection settings come from `DATABASE_URL`, or `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD` / `DB_NAME` (see `knexfile.js` and `.env.example`).

Tables after running **all** migrations (including `20261108_reconcile_schema_with_code.js`). This matches what the route code reads and writes; the migrations are the source of truth, this is a summary:

| Table | Columns |
|-------|---------|
| `users` | `id` (serial), `keycloak_id` (unique), `email`, `display_name` (NOT NULL), `is_deleted`, `created_at`, `updated_at` |
| `api_keys` | `id`, `user_id`, `label`, `provider`, `model`, `usage_count`, `key_hash` (the AES-256-GCM encrypted key), `revoked`, `is_deleted`, `created_at`, `updated_at`. Legacy `secret_key` and `key_hint` are still present but nullable and never written |
| `projects` | `id`, `owner_id`, `name`, `description`, `path`, `metadata` (jsonb), `is_deleted`, `created_at`, `updated_at` |
| `practice_attempts` | `id` (uuid), `user_id`, `exercise_id`, `domain_id`, `passed`, `context_snapshot`, `attempted_at`, `created_at` (full history: one row per attempt) |
| `progress_learn` | `id` (uuid), `user_id`, `lesson_id`, `domain_id`, `completed_at`, `created_at`; unique per user, lesson and domain |
| `progress_exercise` | `id` (uuid), `user_id`, `exercise_id`, `domain_id`, `passed`, `total_attempts`, `first_attempted_at`, `completed_at`, `updated_at`. Created by a migration but **not used by any route** |
| `user_daily_activity` | primary key (`user_id`, `activity_date`), `exercises_completed` |
| `user_struggle_log` | `id` (uuid), `user_id`, `concept_id`, `attempts`, `failures`, `last_attempted_at`; unique per user and concept |
| `analytics_events` | `id`, `user_id` (nullable), `event_type`, `event_metadata` (jsonb), `created_at` |

**Which ID goes in `user_id`.** There are no foreign keys. `practice_attempts`, `progress_learn`, `progress_exercise`, `user_daily_activity` and `user_struggle_log` store the Keycloak `sub` (a string). `api_keys.user_id`, `projects.owner_id` and `analytics_events.user_id` store the internal `users.id` (an integer) as a string, because those columns are `varchar(255)`. Compare them with a stringified value, and take care not to mix the two kinds of ID.

### Schema reconciliation (`20261108_reconcile_schema_with_code.js`)

The original migrations and the route code disagreed on some column names, so a database built only from the older migrations lacked columns the code uses (API keys, Chat, Projects and Analytics failed on it). The reconciliation migration fixes this, and it is idempotent: every step first checks the current state.

| Table | Change |
|-------|--------|
| `api_keys` | add `key_hash` (text, nullable) and `revoked` (boolean, NOT NULL, default `false`); make `secret_key` and `key_hint` nullable |
| `projects` | rename `user_id` to `owner_id` (only if `owner_id` doesn't exist yet), plus the index |
| `analytics_events` | rename `payload` to `event_metadata` (same guard) |

It never drops a column or touches row data, it logs the row count of each affected table before and after, and it is safe on databases that already hold rows. `down()` reverses the two renames, but it keeps `api_keys.key_hash` / `revoked` when any row holds a key, and it keeps `secret_key` / `key_hint` nullable when any row has NULL in them, because restoring them would destroy data or fail. **Existing installs:** run `npm run migrate:status`, then `npm run migrate:latest`; back up the database first.

`announcements` is deliberately **not** recreated: see the note under the route list above.

---

## 🔌 Service Layer

### UserService

**File**: `src/services/UserService.js` (default export: a singleton)

```javascript
class UserService {
  async upsertUser(kauthData)   // insert-or-update from Keycloak token content (sub, email, name, preferred_username)
  async getUserBySub(sub)       // non-deleted user by Keycloak id
}
```

`ensureUser` middleware calls `upsertUser` and puts the row on `req.localUser`, so handlers can use `req.localUser.id` for foreign keys.

### qiskitRunner

**File**: `src/services/qiskitRunner.js`: `callRunner(path, payload, { timeoutMs, res })` (see the circuit section above).

### Encryption

**File**: `src/config/encryption.js`

```javascript
export const Encryption = {
  encrypt(text),        // -> "iv:authTag:ciphertext" (hex)
  decrypt(cipherText),  // -> plaintext
};
```

---

## 🛡️ Security Architecture

### Authentication

The Keycloak client is configured `bearer-only` (`src/config/keycloak.js`): the API validates `Authorization: Bearer <jwt>` and never redirects to a login page.

```
Request includes: Authorization: Bearer <jwt>
    ↓
`protect` (keycloak.protect()) validates the token against the realm
    ↓
Valid?   → req.kauth.grant.access_token.content populated (sub, email, ...)
Invalid / missing / expired → 403 "Access denied" (plain text, not JSON)
```

The access token is short-lived (5 minutes in the default realm). The extension keeps a Keycloak *offline* refresh token and renews the access token through `POST /api/auth/refresh`; the client secret stays on the server. A 401/403 makes the extension refresh once and retry once. Only `REFRESH_EXPIRED` (the refresh token itself is no longer valid, e.g. 30 days idle) sends the user back to sign in.

### Protected Route Pattern

```javascript
import { protect } from '../middleware/auth.js';
import { ensureUser } from '../middleware/ensureUser.js';
import { catchAsync } from '../middleware/errorHandler.js';

router.get('/protected-endpoint', protect, ensureUser, catchAsync(async (req, res) => {
  const data = await db('table').where('user_id', req.localUser.id);
  res.json(data);
}));
```

### Network Exposure and Secrets

- **Everything binds to localhost.** `docker-compose.yml` publishes PostgreSQL (5432), Redis (6379), Keycloak (8080) and the qiskit-runner (5001) on `127.0.0.1` only, and the API listens on `HOST` (default `127.0.0.1`).
- **The qiskit-runner executes arbitrary Python** and has no authentication. It is sandboxed (a fresh process per request in its own process group, read-only container filesystem, 1 CPU / 1 GB / 256 pids limits, `no-new-privileges`), but it must never be exposed to a network.
- Never put secrets in the qiskit-runner environment. Job processes can read the forkserver's start-up environment via /proc.
- Secrets live in `.env` (git-ignored; `.env.example` has placeholders only): `ENCRYPTION_KEY`, `SESSION_SECRET`, `KEYCLOAK_CLIENT_SECRET`, and the Postgres / Keycloak admin passwords read by `docker-compose.yml`. `SESSION_SECRET` is required: the API refuses to start without it (there is no built-in fallback).
- The session cookie is `httpOnly` with `secure: false`, which is right for plain-HTTP localhost; set it to `true` behind HTTPS if the API is ever deployed beyond a single machine.
- **CORS is off by default**, so browsers get no cross-origin access. The VS Code extension calls the API from Node (no `Origin` header) and login is a browser navigation, so neither needs it. To allow a browser app, set `CORS_ORIGINS` to a comma-separated allowlist (e.g. `http://localhost:5173`); only those origins are echoed back, with credentials allowed.

---

## ⚠️ Error Handling

### Error Hierarchy

```
All Errors
├─ AppError (custom, with code and message)
│  └─ Examples: NotFound (404), Unauthorized (401)
│
└─ Native Error (unexpected)
   └─ Converted to 500 Internal Server Error
```

### Global Error Handler

`src/middleware/errorHandler.js`. `AppError(message, status, code?, headers?, line?, rule?, parameters?)` carries an optional machine-readable `code`, optional response `headers` (used for `Retry-After` on `503 RUNNER_BUSY`), for a runtime error in the user's code the `line` and (for a compose/append width mistake) `rule` the runner reported, and for `UNBOUND_PARAMETERS` the unbound parameter names (V2-F1).

```javascript
// Response body
{ "status": "fail" | "error",   // "fail" for 4xx, "error" for 5xx
  "error": "Human-readable message",
  "code": "CIRCUIT_NOT_FOUND",   // only for AppErrors and body-parser errors
  "line": 7,                     // only for EXECUTION_ERROR from a runtime exception (V2-F3)
  "rule": "compose-width",       // only for a compose/append width mistake (V2-F3)
  "parameters": ["θ", "φ"] }     // only for 422 UNBOUND_PARAMETERS, from every analysis route (V2-F1/F4; strings, ≤ 1,000)
```

- Body-parser errors on any route get codes too: too large → `413 PAYLOAD_TOO_LARGE`, malformed JSON → `400 VALIDATION_ERROR`.
- Node system error codes (`ECONNREFUSED`, …) are never exposed as `code`.
- A request whose client disconnected (`CLIENT_CLOSED`) gets no response and is not logged.

Authentication failures are the exception: `keycloak-connect` answers a missing or invalid token with a plain-text **403** ("Access denied") before the handler runs, so clients must treat 401 and 403 alike (the extension refreshes its token once and retries before deciding the user is signed out).

### Throwing Errors

```javascript
import { AppError } from '../middleware/errorHandler.js';

// In route handler
if (!user) {
  throw new AppError('User not found', 404);
}

if (!authorized) {
  throw new AppError('Unauthorized', 401);
}

if (validationFailed) {
  throw new AppError('Invalid input', 400);
}

// With a machine-readable code (spec §12.2)
throw new AppError('Circuit "nope" not found.', 404, 'CIRCUIT_NOT_FOUND');

// Generic error (will be 500)
throw new Error('Database connection failed');
```

---

## 📊 Performance Optimization

### Database Connection Pooling

Knex.js manages the connection pool. `src/config/db.js` builds the instance from `knexfile.js` without a `pool` override, so Knex's defaults apply (for PostgreSQL: 2 to 10 connections). Add a `pool` entry to `knexfile.js` if you need different limits.

### Query Optimization

```javascript
// Bad: N+1 query
const users = await db('users');
for (const user of users) {
  const projects = await db('projects').where('owner_id', String(user.id));
}

// Good: Join query (projects.owner_id is varchar and holds the stringified users.id)
const users = await db('users')
  .leftJoin('projects', db.raw('users.id::text'), 'projects.owner_id')
  .select('users.*', 'projects.name as project_name');

// Or: Multiple queries with Promise.all()
const [users, projects] = await Promise.all([
  db('users'),
  db('projects').where('owner_id', String(userId))
]);
```

### Caching

There is no application-level cache today. Redis holds sessions (`connect-redis`) and the short-lived sign-in records under the `auth:` prefix (60 seconds to 10 minutes).

### Request Timeout

Calls to qiskit-runner go through `callRunner()` (`src/services/qiskitRunner.js`): `fetch` with an `AbortController` that fires on `timeoutMs` (8 s extract, 25 s analysis) or when the client disconnects (`res.on('close')`).

### Rate Limiting

`src/middleware/rateLimit.js`, `express-rate-limit` 7.5.0, in memory (single instance): `/extract` 300 requests/min; `/simulate`, `/statevector`, `/noise`, `/optimize`, `/sweep` and `/equivalence` share 30 requests/min (on-demand runs); `GET /devices` has its own light bucket of 60 requests/min (V2-F5); `/inspect` and `/observable` share their own bucket of 120 requests/min (V2-F4: the extension re-runs them 300 ms after the last slider move, and sends them only while their view is visible). Keyed by Keycloak `sub`, falling back to the client IP. Over the limit: `429 RATE_LIMITED` with `Retry-After`. Agent runs (V2-F7) count each runner call in the same `/extract` or 30/min bucket through `accountRunnerCall` (the stores are shared `MemoryStore`s). `/api/ai`: `POST /agent` 10/min, `GET`/`DELETE /agent/:runId` 300/min, `/models` 20/min.

---

## 🔄 Integration Points

### Frontend Integration

```
Frontend sends HTTP request with JWT
    ↓
Backend validates token
    ↓
Backend processes request
    ↓
Backend returns JSON
    ↓
Frontend handles response
```

---

### qiskit-runner Integration

```
Backend receives /api/circuit/<op>
    ↓
callRunner → POST http://localhost:5001/<op>   (QISKIT_RUNNER_URL)
    ↓
qiskit-runner runs the code in a fresh process forked from its warm pool (isolated container)
    ↓
Returns JSON (metrics, counts, amplitudes, …) or { error, code }
    ↓
Backend returns it to the extension unchanged (errors in the common envelope)
```

The runner is stateless: every request carries the full source and the circuit's variable name, and the runner re-executes it.

---

### Keycloak Integration

```
User authenticates with Keycloak
    ↓
Keycloak issues JWT token
    ↓
Frontend includes token in requests
    ↓
Backend validates the token (bearer-only client, `src/config/keycloak.js`)
    ↓
`ensureUser` upserts the Keycloak user into `users` (created on first request)
    ↓
Handler runs with req.kauth (token claims) and req.localUser (database row)
```

Setup requirements (README, "Keycloak setup"): a realm (`KEYCLOAK_REALM`), a confidential client (`KEYCLOAK_CLIENT_ID`, with a secret in `KEYCLOAK_CLIENT_SECRET` and Standard flow enabled), and the redirect URI `http://localhost:3000/api/auth/callback`. `KEYCLOAK_URL` is the Keycloak base URL without `/auth` (for example `http://localhost:8080`). Keycloak runs in `start-dev` mode with its data in the `keycloak` database of the Postgres container.

---

### PostgreSQL Integration

```
Backend query execution
    ↓
Knex constructs SQL
    ↓
Sends to PostgreSQL
    ↓
PostgreSQL executes
    ↓
Returns result set
    ↓
Knex converts to JavaScript objects
    ↓
Backend processes/returns
```

---

### Redis Integration

```
Session Management:
  User login → Session stored in Redis
  User makes request → Session retrieved from Redis
  User logout → Session deleted from Redis
  
Redis holds sessions and the short-lived `auth:state:*` / `auth:code:*` sign-in records (`REDIS_URL`); no data is cached.
```

---

## 📚 Related Documentation

- **README.md** — User-facing documentation
- **CONTRIBUTING.md** — Contribution guidelines
- **.env.example** — Every environment variable, with placeholders
- **docker-compose.yml** — PostgreSQL, Redis, Keycloak, qiskit-runner (all bound to `127.0.0.1`)
- **../quantum-studio/FRONTEND_ARCHITECTURE.md** — The VS Code extension
- Maintainers' planning documents (not in this repository): `docs/planning/UI_DESIGN_SPEC.md` (UI and API specification)

---

**Last Updated**: 2026-11-08  
**Status**: Current
