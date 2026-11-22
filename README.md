# Quantum Studio — Backend API

Backend API for the Quantum Studio VS Code extension. A Node.js/Express server that handles authentication (Keycloak), circuit extraction (qiskit-runner), user progress tracking (PostgreSQL), AI chat integration (Google Gemini), and session management (Redis).

**Status**: Active Development  
**Latest Version**: 0.1.0 (preview)  
**Node.js**: 20 LTS or later  
**Database**: PostgreSQL 16 (Docker)  
**Cache**: Redis 7 (Docker)

---

## 📋 Table of Contents

1. [Overview](#-overview)
2. [Features](#-features)
3. [Architecture](#-architecture)
4. [Getting Started](#-getting-started)
5. [Development](#-development)
6. [API Endpoints](#-api-endpoints)
7. [Database](#-database)
8. [Configuration](#-configuration)
9. [Security notes](#-security-notes)
10. [Troubleshooting](#-troubleshooting)

---

## 🎯 Overview

Quantum Studio Backend provides:

- **Authentication**: Keycloak OIDC integration with JWT tokens
- **Circuit Extraction**: Proxy to qiskit-runner Docker container for Qiskit circuit analysis
- **AI Integration**: Chat interface to Google Gemini with context awareness
- **User Management**: User profiles, progress tracking, and settings persistence
- **Data Persistence**: PostgreSQL database for users, projects, exercises, and progress
- **Session Management**: Redis-backed session storage
- **API Key Security**: Encrypted storage of AI provider keys (AES-256-GCM)

The backend coordinates between:
- **Frontend** (Quantum Studio VS Code extension) — HTTP REST APIs
- **qiskit-runner** (Docker container) — Circuit extraction and simulation
- **Keycloak** (Auth server) — User authentication
- **PostgreSQL** (Database) — Persistent storage
- **Redis** (Cache) — Session storage
- **Google Gemini** (AI API) — LLM responses

---

## ✨ Features

### Authentication & Authorization
- OpenID Connect (OIDC) via Keycloak
- JWT bearer token validation on protected routes
- Session management with Redis
- **Stay signed in for 30 days.** The sign-in asks Keycloak for `offline_access`, and the extension refreshes its short-lived access token through the backend (the client secret never leaves the API). Closing VS Code doesn't sign you out; 30 days without use, or **Sign out**, does
- The VS Code extension keeps its tokens in VS Code's SecretStorage only; tokens never travel in a URL

### Circuit Extraction
- Proxy endpoints to the qiskit-runner container (Qiskit 2.6.2 / Aer 0.18.2, pinned)
- `extract`: per-circuit metadata (qubits, gates, depth, QASM, text drawing, ...), plus the source line of each instruction and where each one sits in the text drawing
- Analysis: `simulate`, `statevector`, `noise` and `optimize`; every analysis route binds `parameterValues` for circuits with symbolic parameters (`Parameter`, `ParameterVector`), and `extract` lists each circuit's parameters
- `observable` and `sweep`: the exact expectation value ⟨O⟩ of a Pauli observable (Qiskit labels like `ZZ`, or `Z0 Z1` terms), and ⟨O⟩ against one parameter (≤ 50 points)
- `equivalence`: do two circuits do the same thing? Exact, up to global phase, ≤ 10 qubits; every `optimize` result also carries a layout-aware self-check ("behaviour preserved")
- `target` (fake IBM devices): `simulate`, `noise` (model `device`) and `optimize` can run on a **fake IBM device**: a local snapshot of a real chip (its connections, native gates and measured errors) from `qiskit-ibm-runtime`'s `fake_provider`, so you see SWAPs, deeper circuits and noisier results. **No IBM account, no network, no cost.** `GET /devices` lists the 5 curated devices; device runs are limited to 10 qubits (Optimize 15), 14 qubits after routing and 2,000 shots
- `inspect`: the state after every instruction of a circuit (top amplitudes and per-qubit Bloch vectors), for the extension's step-through State Inspector
- Per-user rate limits, structured error codes, timeouts for invalid code and slow runs (configurable, see [Timeouts and pacing](#timeouts-and-pacing))
- Runner hardening: each run uses as many threads as the container's CPU quota allows; a fork bomb in user code gets other requests a clean `503 RUNNER_BUSY` and the runner recovers by itself once it is killed; every Python package in the image is pinned (`qiskit-runner/constraints.txt`)

### AI Chat Integration
- Context-aware Gemini chat proxy
- Includes code context, current circuit, learning level
- Socratic mode for guided learning
- **Agent mode**: give a goal; Gemini (function calling) edits the active file and verifies the edit with the real runner (extract, simulate, statevector, diagnostics, equivalence) within caps (5 edit attempts, 10 runner calls, 2 minutes by default), then returns a proposal the user accepts or rejects in VS Code
- The Gemini key travels in the `x-goog-api-key` header (never in a URL); the model is picked from the models the key offers
- **Privacy**: the active file's text is sent to Google Gemini only when you use Ask or Agent

### User Management
- User profile creation and updates
- Profile synchronization with Keycloak
- Soft deletion for data integrity

### Progress Tracking
- Exercise attempts with results
- Learning progress per lesson
- Daily activity tracking
- Struggle score calculation

### API Key Management
- Secure encrypted storage (AES-256-GCM)
- Per-key model configuration
- Support for multiple providers (Gemini, OpenAI, Anthropic)

---

## 🏗️ Architecture

```text
┌──────────────────────────────────────────────────────┐
│      QUANTUM STUDIO BACKEND (Node.js/Express)        │
├──────────────────────────────────────────────────────┤
│                                                        │
│  Entry: src/index.js                                 │
│    ├─ Validate Environment                           │
│    ├─ Connect Redis                                  │
│    ├─ Setup Sessions + Keycloak                      │
│    └─ Mount Routes                                   │
│                                                        │
│  Routes:                                             │
│  ├─ /api/auth/*       Keycloak login/logout/me       │
│  ├─ /api/circuit/*    Circuit extraction             │
│  ├─ /api/ai/*         Gemini chat proxy              │
│  ├─ /api/users/*      User management                │
│  ├─ /api/api-keys/*   Encrypted key storage          │
│  ├─ /api/practice/*   Exercise tracking              │
│  ├─ /api/progress/*   Progress sync                  │
│  ├─ /api/challenges/* Daily challenges               │
│  ├─ /api/analytics/*  Usage analytics                │
│  ├─ /api/projects/*   Project management             │
│  └─ /health           Health check                   │
│                                                        │
└──────────────────────────────────────────────────────┘
    │              │              │              │
    ▼              ▼              ▼              ▼
Keycloak    PostgreSQL         Redis        qiskit-runner
```

---

## 🚀 Getting Started

Follow these steps in order on a fresh clone. Everything runs on your own machine and binds to `127.0.0.1` only.

### 1. Prerequisites

- **Git**
- **Docker** with **Compose v2** (`docker compose version` must work). Docker runs PostgreSQL, Redis, Keycloak and the Qiskit runner.
- **Redis 6.2 or newer** (the `redis:7` image in `docker-compose.yml` qualifies). Sign-in uses the `GETDEL` command, which older Redis versions don't have. If you point `REDIS_URL` at your own Redis, check it with `redis-cli INFO server`.
- **Node.js 20 LTS or newer** (`node --version`) with npm. The API itself runs on the host, not in Docker.
- `openssl` (to generate secrets; any 64-hex-character random string works instead).

### 2. Clone

```bash
git clone https://github.com/AJ-byte-git/quantum-studio-backend.git
cd quantum-studio-backend
```

### 3. Create `.env` and generate secrets

```bash
cp .env.example .env
```

Open `.env` and replace every `change-me`:

| Variable | How to fill it |
|----------|----------------|
| `ENCRYPTION_KEY` | `openssl rand -hex 32`. Must be exactly **64 hex characters**; with any other length, saving an AI API key fails. Keep a backup: without it, stored AI API keys can't be decrypted. |
| `SESSION_SECRET` | `openssl rand -hex 32` |
| `POSTGRES_PASSWORD` and `DB_PASSWORD` | Pick one password and use it in **both** (they must match). |
| `KEYCLOAK_ADMIN_PASSWORD` | Password for the Keycloak admin console. |
| `KEYCLOAK_CLIENT_SECRET` | Leave as is for now. You copy it from Keycloak in step 7. |

**Already have a Postgres volume from an earlier version?** Keep `POSTGRES_PASSWORD` and `DB_PASSWORD` at the password it was created with (formerly `admin`); a new password only applies to a fresh volume (see [Security notes](#-security-notes)).

Everything else already has a working default (`DB_NAME=project_ext`, hosts `127.0.0.1`, ports, `KEYCLOAK_REALM=quantumstudio`). `.env` is git-ignored; never commit it.

### 4. Start the services

```bash
docker compose up -d
```

This starts PostgreSQL (`:5432`), Redis (`:6379`) and Keycloak (`:8080`). Keycloak takes about a minute on its first start.

Then build and start the Qiskit runner (`:5001`). It is behind a Compose profile, so the command above doesn't start it:

```bash
docker compose --profile qiskit up -d qiskit-runner
```

The first run builds the image, which downloads Qiskit and takes a few minutes. If the build hangs at `pip install`, see [Troubleshooting](#-troubleshooting).

### 5. Database init

PostgreSQL starts with a database named `keycloak`. The API needs a second one, `project_ext`.

- **Fresh install (first `docker compose up`)**: nothing to do. `db/init/01-create-app-db.sql` creates `project_ext` automatically.
- **Existing install** (the Postgres data volume already existed before you pulled this change): the Postgres image runs init scripts **only when the data volume is first created**, so create the database once by hand:

  ```bash
  docker exec -i postgres psql -U admin -d keycloak -c "CREATE DATABASE project_ext;"
  ```

  Use your `POSTGRES_USER` instead of `admin` if you changed it. If the database already exists, this prints `ERROR: database "project_ext" already exists`. That is harmless; carry on.

### 6. Install dependencies and run migrations

```bash
npm install
npm run migrate:latest
```

Check with `npm run migrate:status`. Migrations need Postgres up, `.env` present and `project_ext` created (step 5).

### 7. Keycloak setup

Users sign in through Keycloak, so you need a realm, a client and a user. This is a one-time setup in the Keycloak admin console (written for **Keycloak 24**, the version in `docker-compose.yml`; menu labels may differ slightly in other versions).

1. Open <http://localhost:8080> and click **Administration Console**. Sign in with `KEYCLOAK_ADMIN` / `KEYCLOAK_ADMIN_PASSWORD` from your `.env`.
2. **Create the realm.** Click the realm dropdown at the top left (it shows **master**) → **Create realm**. Set **Realm name** to `quantumstudio` (it must equal `KEYCLOAK_REALM`) and click **Create**. Make sure the new realm is the one selected.
3. **Create the client.** In the left menu go to **Clients** → **Create client**.
   - *General settings*: **Client type** `OpenID Connect`, **Client ID** `quantum-studio-backend` (it must equal `KEYCLOAK_CLIENT_ID`). Click **Next**.
   - *Capability config*: turn **Client authentication** **ON** (this makes it a *confidential* client with a secret) and make sure **Standard flow** is ticked. Click **Next**.
   - *Login settings*: set **Valid redirect URIs** to `http://localhost:3000/api/auth/callback`. Click **Save**.
4. **Copy the client secret.** Open the client's **Credentials** tab, copy **Client secret**, and paste it into `.env` as `KEYCLOAK_CLIENT_SECRET`.
5. **Create a user.** Go to **Users** → **Create new user**. Fill in **Username** (and, recommended, **Email**, **First name**, **Last name**) and click **Create**. Open the **Credentials** tab → **Set password**, enter a password, switch **Temporary** **OFF**, and save.
6. *(Optional)* **Let people register themselves.** **Realm settings** → **Login** tab → turn **User registration** **ON**. A **Register** link then appears on the login page.

If you changed `PORT` in `.env`, use that port in the redirect URI. The API builds the callback URL as `http://localhost:<PORT>/api/auth/callback`.

**Token lifetimes (Realm settings → Tokens, and Sessions).** The defaults work; nothing here needs changing:

| Setting | Effect |
|---------|--------|
| **Access Token Lifespan** (default 5 min is fine) | How long one access token is valid. The extension refreshes it silently about a minute before it ends. |
| **Offline Session Idle** (default 30 days) | How long a sign-in survives without use. This is the "remember me" period: the extension signs in with an *offline* refresh token, so it keeps working across VS Code restarts until it has been idle this long. |
| **Offline Session Max** (default off) | Left disabled, so the sign-in does not end after a fixed total time. |
| **Revoke Refresh Token** (default off) | If you turn it on, Keycloak rotates the refresh token on every refresh. The extension stores the new one, so both settings work. |

**`offline_access`** must be allowed for the client. In Keycloak 24 it is an *optional client scope* of every new client and a default role of new users, so nothing needs changing. If sign-in stops with "Keycloak issued no refresh token" in the API log, open the client → **Client scopes** and make sure `offline_access` is listed (type *Optional*), and that the user has the `offline_access` realm role.

**Signing out** ends the Keycloak session behind the extension's tokens (the API calls Keycloak's logout and revoke endpoints; no browser tab opens), so the next sign-in asks for the password again.

### 8. Start the API

```bash
npm start
```

The API reads `.env` at startup. Restart it after any `.env` change (including the client secret from step 7). It stops with a clear message if a required variable is missing.

### 9. Verify

```bash
curl http://localhost:3000/health
# {"status":"ok","timestamp":"...","timeouts":{"extractMs":8000,"analyzeMs":25000}}

curl http://localhost:5001/health
# {"status":"ok","qiskit":"2.6.2","python":"3.12.16","pool":{"ready":true,"inFlight":0,"max":4,"preloaded":[...],"deviceLane":{...}},"limits":{"execTimeoutS":5,"analyzeTimeoutS":20,"threads":1}}
```

Then open the Quantum Studio extension in VS Code and sign in with the user from step 7.

---

## 💻 Development

### Commands

```bash
npm install              # Install dependencies
npm start                # Start the API
npm run migrate:latest   # Run all pending migrations
npm run migrate:rollback # Roll back the last batch of migrations
npm run migrate:status   # Show applied / pending migrations
```

### Project Structure

```
quantum-studio-backend/
├── src/
│   ├── index.js                    # Entry point
│   ├── config/
│   │   ├── keycloak.js             # Keycloak + Redis session setup
│   │   ├── db.js                   # Knex connection
│   │   └── encryption.js           # AES-256-GCM helpers
│   ├── middleware/
│   │   ├── errorHandler.js         # AppError, global error handling
│   │   ├── auth.js                 # protect, getUser
│   │   ├── ensureUser.js           # Upserts the Keycloak user
│   │   └── rateLimit.js            # Circuit endpoint rate limits
│   ├── routes/                     # auth, circuit, ai, users, apiKeys, practice,
│   │                               # progress, projects, challenges, analytics
│   ├── services/
│   │   ├── UserService.js          # User upsert / lookup
│   │   └── qiskitRunner.js         # Client for the qiskit-runner
│   └── models/
│       └── migrations/             # Knex migrations
├── qiskit-runner/                  # Dockerised Qiskit service (Flask)
├── db/init/                        # SQL run on first Postgres start
├── .env.example
├── package.json
├── knexfile.js
├── docker-compose.yml
└── README.md
```

---

## 📡 API Endpoints

### Authentication

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/auth/login?redirect=<url>&nonce=<n>` | GET | No | Start the Keycloak login. `redirect` must be `http://127.0.0.1:<port>/…` or `http://localhost:<port>/…` (otherwise 400) |
| `/api/auth/callback` | GET | No | Keycloak's return URL: exchanges the code, then sends the browser to `<redirect>?code=<one-time code>` |
| `/api/auth/exchange` | POST | No | `{ code }` → `{ accessToken, refreshToken, expiresIn, refreshExpiresIn }`, once |
| `/api/auth/refresh` | POST | No | `{ refreshToken }` → new tokens (30 per minute per IP) |
| `/api/auth/logout` | POST | No | `{ refreshToken }` → 204; ends the Keycloak session (used by the extension) |
| `/api/auth/logout` | GET | No | Browser logout + Keycloak redirect (kept for compatibility) |
| `/api/auth/me` | GET | JWT | Get current user profile |
| `/api/auth/token` | GET | JWT | Return the current access token |

A request without a valid token to a protected route gets a plain-text **403**. The token routes answer with `INVALID_AUTH_CODE` (400), `REFRESH_EXPIRED` (401) and `AUTH_UNAVAILABLE` (502); see [BACKEND_ARCHITECTURE.md](BACKEND_ARCHITECTURE.md).

### Circuit Extraction and Analysis

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/circuit/extract` | POST | JWT | Extract circuits from Python code |
| `/api/circuit/simulate` | POST | JWT | Run shots on the Aer simulator |
| `/api/circuit/statevector` | POST | JWT | Final statevector |
| `/api/circuit/noise` | POST | JWT | Simulate under a noise model |
| `/api/circuit/optimize` | POST | JWT | Transpile at optimization level 0–3 |
| `/api/circuit/inspect` | POST | JWT | Every step of a circuit's unitary prefix: amplitudes and Bloch vectors (≤ 12 qubits, ≤ 200 steps) |
| `/api/circuit/observable` | POST | JWT | Exact ⟨O⟩ of a Pauli observable for the (parameter-bound) circuit (≤ 16 qubits) |
| `/api/circuit/sweep` | POST | JWT | ⟨O⟩ at 2–50 values of one parameter (≤ 16 qubits) |
| `/api/circuit/equivalence` | POST | JWT | Are two circuits of the same file equal up to global phase? Process fidelity if not (≤ 10 qubits) |
| `/api/circuit/devices` | GET | JWT | The curated fake IBM devices (name, qubits, native gates, snapshot date); `simulate`, `noise` and `optimize` take a `target` |

Errors use the envelope `{ "status": "fail" | "error", "error": "...", "code": "..." }`. Details of each request body are in `BACKEND_ARCHITECTURE.md`.

**Request**:
```json
{ "code": "from qiskit import QuantumCircuit\nqc = QuantumCircuit(2)\nqc.h(0)" }
```

**Response**:
```json
{
  "success": true,
  "circuits": [{ "name": "qc", "num_qubits": 2, "num_gates": 1, "qasm": "..." }],
  "error": null
}
```

### AI Chat

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/ai/chat` | POST | JWT | Send message to Gemini (Ask) |
| `/api/ai/models` | POST | JWT | Models a key being added offers (validates it; never stored) |
| `/api/ai/models?apiKeyId=` | GET | JWT | Models a saved key offers, and whether its stored model still exists |
| `/api/ai/agent` | POST | JWT | Start an agent run on a file (one active run per user) |
| `/api/ai/agent/:runId` | GET | JWT | Poll a run: status, run log, proposal, usage |
| `/api/ai/agent/:runId` | DELETE | JWT | Cancel a run |

### User Management

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/users/me` | GET | JWT | Get current user |
| `/api/users` | POST | JWT | Create or merge a user |
| `/api/users/:id` | DELETE | JWT | Soft-delete yourself (or admin) |

### API Keys

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/api-keys` | GET | JWT | List stored keys |
| `/api/api-keys` | POST | JWT | Store new key (encrypted) |
| `/api/api-keys/:id` | PATCH | JWT | Change a key's model |
| `/api/api-keys/:id` | DELETE | JWT | Delete key |

### Progress & Practice

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/practice` | POST/GET | JWT | Submit attempt / get history |
| `/api/progress/learn` | GET/POST | JWT | Get / mark completed lessons |
| `/api/challenges/daily` | GET | JWT | Get daily challenge |

---

## 🗄️ Database

The application database is `project_ext` (created by `db/init/01-create-app-db.sql`, see [Database init](#5-database-init)). The tables (users, api_keys, projects, practice_attempts, progress_learn, progress_exercise, user_daily_activity, user_struggle_log, analytics_events) are created by the Knex migrations in `src/models/migrations/`. See `BACKEND_ARCHITECTURE.md` for a column summary and for a known mismatch between some route code and the migrations.

### Migrations

```bash
npm run migrate:latest   # Run pending
npm run migrate:rollback # Roll back the last batch
npm run migrate:status   # Check status
```

**Upgrading an existing database.** `20261108_reconcile_schema_with_code.js` aligns older databases with the column names the API uses (`api_keys.key_hash` / `revoked`, `projects.owner_id`, `analytics_events.event_metadata`). It is idempotent and never drops data, but back up the database first (`pg_dump`), then run `npm run migrate:latest`. Until it has run, the API-key, Chat, Projects and Analytics endpoints fail on a database built from the older migrations.

---

## ⚙️ Configuration

All configuration lives in `.env` (copy `.env.example`, which documents every variable). `docker-compose.yml` reads the same file for the Postgres and Keycloak admin credentials.

### Required environment variables

The API refuses to start without these:

| Variable | Purpose |
|----------|---------|
| `DATABASE_URL` or `DB_HOST` | PostgreSQL connection |
| `REDIS_URL` | Redis connection |
| `KEYCLOAK_URL` | Keycloak base URL (`http://localhost:8080`, no `/auth`) |
| `KEYCLOAK_REALM` | Keycloak realm name |
| `KEYCLOAK_CLIENT_ID` | OAuth2 client ID |
| `ENCRYPTION_KEY` | 64 hex characters (32 bytes) for AES-256-GCM |
| `SESSION_SECRET` | Signs the session cookie (`openssl rand -hex 32`). Required: there is no built-in default. |

Optional: `CORS_ORIGINS`, a comma-separated list of browser origins allowed to call the API (default: empty, so **no** cross-origin access). The VS Code extension calls the API from Node and doesn't need it. Set it only if a browser app must talk to the API directly.

`KEYCLOAK_CLIENT_SECRET`, `HOST`, `PORT`, `QISKIT_RUNNER_URL` and the `DB_*` variables are also read; see `.env.example`. If you change `PORT` or `HOST`, set the extension's `quantumStudio.backendUrl` setting to match. AI provider keys (e.g. Gemini) are not environment variables: each user stores their own in the extension's Settings, and they are saved encrypted.

### Timeouts and pacing

Optional; leave them unset to keep the defaults. Each must be a whole number in the range shown in `.env.example`, or the API refuses to start, and the API logs the effective values once at start-up.

A request passes three layers, and each must wait **longer** than the one behind it, so the inner layer can report what went wrong first: **runner < API < extension**. At start-up the API reads the runner's timeouts from its `/health` and warns if its own are not longer; the extension warns once if its settings are not longer than the API's (which the API's unauthenticated `/health` reports).

| Knob | Where | Default | Controls |
|---|---|---|---|
| `EXEC_TIMEOUT` | runner, `docker-compose.yml` | `5` s | Running user code for extraction |
| `ANALYZE_TIMEOUT` | runner, `docker-compose.yml` | `20` s | One analysis run |
| `EXTRACT_TIMEOUT_MS` | API, `.env` | `8000` | API → runner, `/api/circuit/extract` |
| `ANALYZE_TIMEOUT_MS` | API, `.env` | `25000` | API → runner, every analysis route and `/devices` (also the agent's runner calls) |
| `AGENT_TIMEOUT_MS` | API, `.env` | `120000` | Wall-clock cap of one Agent-mode run |
| `GEMINI_TIMEOUT_MS` | API, `.env` | `30000` | One Gemini request (Ask and Agent) |
| `GEMINI_RPM_FLASH_LITE` / `GEMINI_RPM_OTHER` | API, `.env` | `15` / `5` | Assumed Gemini requests per minute (Agent pacing); raise only if your key's tier allows more |
| `quantumStudio.timeouts.extractMs` | extension setting | `10000` | Extension → API, extraction |
| `quantumStudio.timeouts.analyzeMs` | extension setting | `30000` | Extension → API, analysis |
| `quantumStudio.backendUrl` | extension setting | `http://localhost:3000` | Where the extension finds this API |

### Tuning the Qiskit runner

CPU, memory, qubit caps, runner timeouts and concurrency are set in `docker-compose.yml` under `qiskit-runner` (`cpus`, `memory`, `MAX_SIM_QUBITS`, `MAX_SV_QUBITS`, `EXEC_TIMEOUT`, `ANALYZE_TIMEOUT`, `MAX_CONCURRENT_JOBS`). Simulation runs on your own machine and can keep a CPU core busy; see the *Limitations* section of the frontend README. After editing, apply the change with `docker compose --profile qiskit up -d qiskit-runner`.

`MAX_CONCURRENT_JOBS` (default `4`) is how many requests the runner executes at once. Qiskit is loaded once at start-up and each request runs in a fresh process forked from it. When every slot is busy, a request waits up to 2 seconds, then gets `503 RUNNER_BUSY` with `Retry-After: 1`; the extension treats that as a temporary error. More slots need more CPU and memory: raise `cpus` and `memory` with it.

The container can run at most 256 processes and threads together (`pids` under `deploy.resources.limits`), which stops runaway process creation in user code. While user code holds that cap (a fork bomb), other requests get `503 RUNNER_BUSY` at once; the run is killed at its timeout, a sweeper also removes processes that escaped its process group, and the runner recovers by itself (`qiskit-runner/test_forkbomb.py` checks this in a throwaway container).

Simulation libraries (OpenBLAS, OpenMP, Aer) use as many threads as the container's CPU quota allows (`cpus`, rounded up; 1 by default), not one per CPU of the host: with `cpus: "1.0"`, more threads only made runs slower. Set `OMP_NUM_THREADS` under `environment:` to override it. Measured with all V2 features: idle 22 processes and threads, peak 30 under 4 concurrent noise runs.

### Runner dependencies

`qiskit-runner/requirements.txt` names the 6 direct dependencies; `qiskit-runner/constraints.txt` pins **every** package in the image (numpy, scipy, rustworkx, … and pip itself), and the Dockerfile installs with `pip install -r requirements.txt -c constraints.txt`, so a rebuild gets exactly the verified versions. To update a dependency:

1. Change `requirements.txt`, and remove `-c constraints.txt` from the two `pip install` lines in the Dockerfile for one build.
2. `docker build --network host -t quantum-studio-backend-qiskit-runner ./qiskit-runner`, then run the runner tests (`qiskit-runner/test_*.py`).
3. Regenerate the lock, keeping its header: `docker run --rm --entrypoint /opt/venv/bin/pip quantum-studio-backend-qiskit-runner freeze --all`.
4. Put `-c constraints.txt` back and build again; `pip freeze --all` in the new image must equal the file.

---

## 🔒 Security notes

- **Everything binds to localhost.** `docker-compose.yml` publishes PostgreSQL, Redis, Keycloak and the runner on `127.0.0.1` only, and the API listens on `HOST` (default `127.0.0.1`). Don't change these to `0.0.0.0` or remove the `127.0.0.1:` prefix unless you understand the exposure.
- **The qiskit-runner executes arbitrary Python code** from whatever it receives, and has no authentication. Never expose port 5001 to a network or the internet, and don't put a reverse proxy in front of it.
- **Change the default passwords.** Set `POSTGRES_PASSWORD`, `KEYCLOAK_ADMIN_PASSWORD` and the secrets in `.env`. If the variables are unset, Compose falls back to the old `admin` / `admin` defaults.
- **Password changes only take effect on a fresh Postgres volume.** Postgres stores its user and password when the data volume is created, so editing `POSTGRES_PASSWORD` later has no effect on an existing install. Either change the password inside Postgres (`ALTER USER admin PASSWORD '...';`) and update `DB_PASSWORD` to match, or start over with `docker compose down -v` (**this deletes all data**, including Keycloak users). The Keycloak admin password behaves the same way: it is applied only when the admin user is first created.
- Keep `.env` private and back up `ENCRYPTION_KEY`.

---

## 🐛 Troubleshooting

### Database Connection Failed
Check the `DB_*` values (or `DATABASE_URL`) in `.env` and confirm PostgreSQL is running (`docker compose ps`). `DB_USER` / `DB_PASSWORD` must match what the Postgres volume was created with. If the error is `database "project_ext" does not exist`, run the command in [step 5, Database init](#5-database-init).

### Keycloak Authentication Failed
Verify `KEYCLOAK_CLIENT_ID` and `KEYCLOAK_CLIENT_SECRET` match the Keycloak admin console (client → **Credentials**), that the redirect URI is exactly `http://localhost:3000/api/auth/callback`, and restart the API after editing `.env`.

### Signed Out Right After Signing In, or "Keycloak issued no refresh token"
See the token and `offline_access` notes at the end of [step 7](#7-keycloak-setup). The sign-in needs Redis 6.2 or newer (it parks the one-time code there for 60 seconds and reads it with `GETDEL`), so check `docker compose ps` too.

### Circuit Extraction Unavailable
Check the runner: `curl http://localhost:5001/health`, and confirm `QISKIT_RUNNER_URL` points to port **5001**. If it isn't running: `docker compose --profile qiskit up -d qiskit-runner`.

### Runner image build hangs at `pip install`
On some networks PyPI times out over IPv4, so `docker compose build` stalls. Build the image with host networking instead, then start the runner:

```bash
docker build --network host -t quantum-studio-backend-qiskit-runner ./qiskit-runner
docker compose --profile qiskit up -d qiskit-runner
```

### Encryption Key Invalid
`ENCRYPTION_KEY` must be exactly 64 hex characters. Generate one with `openssl rand -hex 32` (or `node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"`).

### Port already in use
Another program is using 5432, 6379, 8080, 5001 or 3000. Stop it, or change the left-hand port in `docker-compose.yml` (keep the `127.0.0.1:` prefix) and the matching URL in `.env`. The extension expects the API on port 3000.

---

## 📚 Related Documentation

- `CONTRIBUTING.md` — Contribution guidelines
- `BACKEND_ARCHITECTURE.md` — Architecture deep-dive
- [Quantum Studio extension](https://github.com/AJ-byte-git/quantum-studio) — the VS Code extension this backend serves

---

## 📞 Support

Questions and bug reports: please open an [issue](https://github.com/AJ-byte-git/quantum-studio-backend/issues).

---

## 📄 License

[MIT](LICENSE). Copyright (c) 2026 Anirudha Joshi.

---

**Last Updated**: 2026-11-08  
**Status**: Active Development
