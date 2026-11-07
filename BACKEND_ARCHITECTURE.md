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

**Document Version**: 2.0 (circuit endpoints `/api/circuit/*`, qiskit-runner sandbox)  
**Last Updated**: 2026-11-07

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
│    │  └─ Connect Database                                │
│    │                                                       │
│    ├─ Middleware Stack                                   │
│    │  ├─ CORS                                            │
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
│    ├─ Encryption (AES-256-GCM)                           │
│    └─ Route-specific services                            │
│                                                            │
│  Middleware (Cross-cutting concerns)                     │
│    ├─ errorHandler (Global error catching)              │
│    ├─ auth.js (Custom auth logic)                        │
│    ├─ rateLimit.js (extract 300/min, analyze 30/min)     │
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
   └─ process.env.* via 'dotenv/config'

2. Validate critical environment
   └─ Check: KEYCLOAK_URL, ENCRYPTION_KEY, DB_*, REDIS_URL
   └─ Fail fast if missing

3. Create Express app
   └─ app = express()

4. Apply core middleware
   ├─ CORS
   └─ JSON body parser

5. Connect external services (in async start())
   ├─ Redis connection
   ├─ Session middleware setup
   ├─ Keycloak middleware initialization
   └─ Database verification

6. Mount routes
   ├─ /api/auth/* (Auth routes)
   ├─ /api/quantum/* (Circuit extraction)
   ├─ /api/ai/* (AI chat)
   ├─ /api/users/* (User management)
   ├─ /api/api-keys/* (Key storage)
   ├─ /api/practice/* (Exercise tracking)
   ├─ /api/progress/* (Progress sync)
   ├─ /api/projects/* (Project management)
   ├─ /api/challenges/* (Daily challenges)
   ├─ /api/analytics/* (Usage analytics)
   └─ /health (Health check)

7. Mount error handler
   └─ Global catch-all for errors

8. Start listening
   └─ app.listen(PORT)
   └─ Log: "Server running on http://..."
```

### Fail-Fast Validation

```javascript
// Before any request handling
const requiredEnv = ['KEYCLOAK_URL', 'ENCRYPTION_KEY', ...];
const missing = requiredEnv.filter(k => !process.env[k]);

if (missing.length > 0) {
  throw new Error(`Missing environment: ${missing.join(', ')}`);
  // Process exits, logs error
}
```

---

## 📡 Request Flow

### Complete Request Lifecycle

```
HTTP Request from Frontend
    ↓
CORS Middleware
    ├─ Check origin
    └─ Allow/reject
    ↓
JSON Parser Middleware
    ├─ Parse body
    └─ Attach to req.body
    ↓
Session Middleware
    ├─ Retrieve session from Redis
    └─ Attach to req.session
    ↓
Keycloak Middleware
    ├─ Extract JWT from Authorization header
    ├─ Validate token signature
    ├─ Check expiration
    ├─ Attach user to req.kauth
    └─ Continue if valid, 401 if invalid
    ↓
Route Handler (if public) OR Keycloak.protect() (if protected)
    ├─ Extract user ID from req.kauth
    ├─ Validate request parameters
    ├─ Call service layer
    ├─ Query database
    └─ Return response
    ↓
Response sent to Frontend

OR (on error)

    ↓
Error thrown (AppError or native Error)
    ↓
Global Error Handler Middleware
    ├─ Extract error code, message
    ├─ Log error details
    ├─ Format error response
    └─ Send JSON error
    ↓
Client receives: { status: code, message: msg, timestamp: ... }
```

---

## 🔌 Route Structure

### Auth Routes (`/api/auth/*`)

**File**: `src/routes/auth.js`

```
POST   /api/auth/login          → Initiate Keycloak login
GET    /api/auth/callback       → OAuth2 callback
POST   /api/auth/logout         → Logout (protected)
GET    /api/auth/me             → Get current user (protected)
POST   /api/auth/refresh        → Refresh token (protected)
```

**Flow**:

```
User clicks "Login" in VS Code
    ↓
Extension calls POST /api/auth/login
    ↓
Backend generates Keycloak authorization URL
    ↓
Backend returns { redirectUrl: '...' }
    ↓
Frontend opens URL in browser
    ↓
User authenticates with Keycloak
    ↓
Keycloak redirects to /api/auth/callback?code=...
    ↓
Backend exchanges code for JWT token
    ↓
Backend stores token in session (Redis)
    ↓
Backend returns { token, user: { id, name, email } }
    ↓
Frontend stores token in SecretStorage
    ↓
All subsequent requests include: Authorization: Bearer $TOKEN
```

### Circuit Endpoints (`/api/circuit/*`)

**Files**: `src/routes/circuit.js`, `src/services/qiskitRunner.js`, `src/middleware/rateLimit.js`
**Contract**: `docs/planning/UI_DESIGN_SPEC.md` §12 (copied in `docs/architecture/API_DOCUMENTATION.md`)

```
POST   /api/circuit/extract       (protected, 300 req/min)   { code }
POST   /api/circuit/simulate      (protected, 30 req/min*)   { code, circuit, shots = 1000, seed? }
POST   /api/circuit/statevector   (protected, 30 req/min*)   { code, circuit }
POST   /api/circuit/noise         (protected, 30 req/min*)   { code, circuit, model, p, shots = 1000, seed? }
POST   /api/circuit/optimize      (protected, 30 req/min*)   { code, circuit, level = 2 }
* the four analysis routes share one bucket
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
            shots 1–100,000, p 0–0.5, level 0–3, model ∈ 5 models, seed safe integer
            → 400 VALIDATION_ERROR / 413 PAYLOAD_TOO_LARGE
    ↓
callRunner(path, payload, { timeoutMs, res })
    POST ${QISKIT_RUNNER_URL:-http://localhost:5001}/<op>
    8 s for /extract, 25 s for analysis; aborted if the client disconnects
    ├─ connection refused     → 502 RUNNER_UNAVAILABLE
    ├─ runner 5xx             → 502 INTERNAL_ERROR (runner's message passes through)
    ├─ invalid JSON body      → 502 INTERNAL_ERROR
    ├─ no answer in time      → 504 RUNNER_TIMEOUT
    └─ runner 4xx/422         → passed through with its code
    ↓
200: /extract → { success, circuits, error };  analysis → { success, circuit, result, meta }
```

### qiskit-runner (`qiskit-runner/`, port 5001)

| Module | Role |
|--------|------|
| `app.py` | Flask app served by gunicorn (`gthread`): `/health`, `/extract`, `/simulate`, `/statevector`, `/noise`, `/optimize`. Validates requests, runs the extractor/analyzer in a fresh Python subprocess (own process group, stripped env) with a timeout (`EXEC_TIMEOUT` 5 s for extract, `ANALYZE_TIMEOUT` 20 s for analysis; the whole group is killed on timeout), and maps error codes to HTTP statuses |
| `sandbox.py` | Imported inside that subprocess: executes the user code in a fresh namespace, protects stdout at fd level so `print()` cannot corrupt the JSON, turns failures into error codes (with line numbers), finds circuits and computes stats |
| `circuit_extractor.py` | `/extract`: `name, qasm, textDraw, num_qubits, num_gates, framework, depth, tCount, twoQubitGates, numClbits, unusedQubits, hasMeasurements, ops` per circuit, in definition order |
| `circuit_analyzer.py` | Simulate (AerSimulator; `measure_all` on a copy if the circuit has no measurements), statevector (final measurements removed, ≤ 64 terms), noise (5 Aer noise models on the circuit transpiled to `rz, sx, x, cx` at level 0; Hellinger fidelity), optimize (preset pass manager, level 0 vs requested level) |

Limits: `MAX_SIM_QUBITS` 20, `MAX_SV_QUBITS` 16, container memory 1 GB. Image `python:3.12.16-slim` with pinned `qiskit==2.6.2`, `qiskit-aer==0.18.2`, `flask==3.1.3`, `gunicorn==26.2.0`.

Build and start (on the dev machine `docker compose build` hangs at pip, because PyPI times out over IPv4):

```bash
docker build --network host -t quantum-studio-backend-qiskit-runner ./qiskit-runner
docker compose --profile qiskit up -d qiskit-runner
curl -s localhost:5001/health     # {"python":"3.12.16","qiskit":"2.6.2","status":"ok"}
```

### AI Chat (`/api/ai/*`)

**File**: `src/routes/ai.js`

```
POST   /api/ai/chat (protected)
```

**Request**:

```json
{
  "message": "How does entanglement work?",
  "context": {
    "code": "...",
    "circuit": { "num_qubits": 2 },
    "currentLesson": "entanglement"
  }
}
```

**Flow**:

```
Frontend sends message + context
    ↓
Backend retrieves user's API key (encrypted in DB)
    ↓
Backend decrypts key (in-memory only)
    ↓
Backend constructs Gemini prompt with context
    ↓
Backend calls Google Gemini API
    ↓
Gemini returns response
    ↓
Backend encrypts response (optional)
    ↓
Backend returns { response: '...', metadata: {} }
    ↓
Backend logs usage (not the key, just usage)
    ↓
Frontend displays in chat
```

### User Management (`/api/users/*`)

**File**: `src/routes/users.js`

```
GET    /api/users/profile       → Get user profile (protected)
PUT    /api/users/profile       → Update profile (protected)
GET    /api/users/settings      → Get settings (protected)
PUT    /api/users/settings      → Update settings (protected)
DELETE /api/users/account       → Delete account (protected, soft delete)
```

### API Keys (`/api/api-keys/*`)

**File**: `src/routes/apiKeys.js`

```
GET    /api/api-keys            → List keys (protected, no secrets returned)
POST   /api/api-keys            → Store new key (protected, encrypted)
DELETE /api/api-keys/:id        → Delete key (protected)
```

**Security**:

```
Encryption workflow:
  1. User submits API key
  2. Backend generates random IV (16 bytes)
  3. Backend encrypts key: AES-256-GCM(key, IV, AAD=userId)
  4. Backend stores: { encrypted_data, iv, auth_tag }
  5. Key never appears in logs or responses
  
Decryption workflow:
  1. Backend retrieves encrypted data
  2. Backend decrypts: AES-256-GCM decrypt(encrypted_data, IV, AAD=userId)
  3. Decrypted key only exists in memory
  4. Key never returned to frontend
  5. Decrypted key used to call Gemini
```

### Practice Tracking (`/api/practice/*`)

**File**: `src/routes/practice.js`

```
POST   /api/practice/submit     → Submit exercise attempt (protected)
GET    /api/practice/history    → Get past attempts (protected)
```

### Progress (`/api/progress/*`)

**File**: `src/routes/progress.js`

```
GET    /api/progress/lessons    → Get progress per lesson (protected)
PUT    /api/progress/update     → Update progress (protected)
GET    /api/progress/struggle   → Get struggle metrics (protected)
```

---

## 🗄️ Database Schema

### Users

```sql
CREATE TABLE users (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  keycloak_id VARCHAR(255) UNIQUE NOT NULL,
  email VARCHAR(255),
  name VARCHAR(255),
  created_at TIMESTAMP DEFAULT NOW(),
  updated_at TIMESTAMP DEFAULT NOW(),
  is_deleted BOOLEAN DEFAULT FALSE
);
```

**Purpose**: Core user records synced from Keycloak

---

### API Keys

```sql
CREATE TABLE api_keys (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES users(id),
  provider VARCHAR(50) NOT NULL,           -- 'gemini', 'openai'
  encrypted_key TEXT NOT NULL,             -- AES-256-GCM encrypted
  model VARCHAR(100),                      -- 'gemini-2.0-flash'
  created_at TIMESTAMP DEFAULT NOW(),
  used_at TIMESTAMP,
  is_deleted BOOLEAN DEFAULT FALSE,
  
  INDEX user_id_idx ON api_keys(user_id)
);
```

**Purpose**: Securely store user's external API keys

---

### Practice Attempts

```sql
CREATE TABLE practice_attempts (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES users(id),
  exercise_id VARCHAR(255) NOT NULL,
  code TEXT,                               -- Code submitted
  result VARCHAR(50),                      -- 'pass', 'fail'
  feedback TEXT,                           -- Grading feedback
  created_at TIMESTAMP DEFAULT NOW(),
  
  INDEX user_exercise_idx ON practice_attempts(user_id, exercise_id)
);
```

**Purpose**: Track all exercise attempts for learning analytics

---

### Progress Learn

```sql
CREATE TABLE progress_learn (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES users(id),
  lesson_id VARCHAR(255) NOT NULL,
  status VARCHAR(50),                      -- 'not_started', 'in_progress', 'completed'
  completed_at TIMESTAMP,
  updated_at TIMESTAMP DEFAULT NOW(),
  
  UNIQUE(user_id, lesson_id),
  INDEX user_status_idx ON progress_learn(user_id, status)
);
```

**Purpose**: Track learning progress per lesson

---

### Projects

```sql
CREATE TABLE projects (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES users(id),
  name VARCHAR(255) NOT NULL,
  path VARCHAR(1024),
  synced_at TIMESTAMP,
  created_at TIMESTAMP DEFAULT NOW(),
  is_deleted BOOLEAN DEFAULT FALSE,
  
  INDEX user_projects_idx ON projects(user_id, is_deleted)
);
```

**Purpose**: Store user's synced quantum projects

---

## 🔌 Service Layer

### UserService

**File**: `src/services/UserService.js`

```typescript
export class UserService {
  // User CRUD
  async createUser(keycloakId, email, name)
  async getUser(userId)
  async updateUser(userId, updates)
  
  // Sync operations
  async syncUserWithKeycloak(keycloakId, keycloakUserData)
  
  // Settings
  async getSettings(userId)
  async updateSettings(userId, settings)
}
```

**Usage**:

```javascript
const user = await userService.createUser(
  'keycloak-uuid',
  'user@example.com',
  'John Doe'
);
```

---

### Encryption Service

**File**: `src/services/Encryption.js`

```typescript
export class EncryptionService {
  encrypt(plaintext: string): { encrypted: string, iv: string, tag: string }
  decrypt(encrypted: string, iv: string, tag: string): string
}
```

**Usage**:

```javascript
const { encrypted, iv, tag } = encryptionService.encrypt(apiKey);

// Store
await db('api_keys').insert({
  encrypted_key: encrypted,
  iv,
  auth_tag: tag
});

// Retrieve and decrypt
const key = encryptionService.decrypt(row.encrypted_key, row.iv, row.auth_tag);
```

---

## 🛡️ Security Architecture

### Authentication Flow

```
User has JWT token (from Keycloak via frontend)
    ↓
Request includes: Authorization: Bearer $JWT_TOKEN
    ↓
Keycloak Middleware validates:
    ├─ Signature (using Keycloak's public key)
    ├─ Expiration
    ├─ Issuer
    └─ Audience
    ↓
Valid? → req.kauth.grant.access_token populated
Invalid? → 401 Unauthorized
    ↓
Route can access: req.kauth.grant.access_token.content.sub (user ID)
```

### Protected Route Pattern

```javascript
router.get('/protected-endpoint', keycloak.protect(), async (req, res, next) => {
  try {
    // User ID always available
    const userId = req.kauth.grant.access_token.content.sub;
    
    // Do something with user ID
    const data = await db('table').where('user_id', userId);
    
    res.json(data);
  } catch (error) {
    next(error);  // Pass to error handler
  }
});
```

### Token Refresh

Tokens have expiration (typically 1 hour). Before calling external APIs, check expiration:

```javascript
if (req.kauth.grant.isExpired()) {
  await req.kauth.grant.refresh();
}

// Now req.kauth.grant.access_token is fresh
```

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

`src/middleware/errorHandler.js`. `AppError(message, status, code?)` carries an optional machine-readable `code`.

```javascript
// Response body
{ "status": "fail" | "error",   // "fail" for 4xx, "error" for 5xx
  "error": "Human-readable message",
  "code": "CIRCUIT_NOT_FOUND" }  // only for AppErrors and body-parser errors
```

- Body-parser errors on any route get codes too: too large → `413 PAYLOAD_TOO_LARGE`, malformed JSON → `400 VALIDATION_ERROR`.
- Node system error codes (`ECONNREFUSED`, …) are never exposed as `code`.
- A request whose client disconnected (`CLIENT_CLOSED`) gets no response and is not logged.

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

Knex.js manages connection pool automatically:

```javascript
const db = knex({
  client: 'pg',
  connection: { ... },
  pool: {
    min: 2,
    max: 10   // Adjust based on load
  }
});
```

### Query Optimization

```javascript
// Bad: N+1 query
const users = await db('users');
for (const user of users) {
  const projects = await db('projects').where('user_id', user.id);
}

// Good: Join query
const users = await db('users')
  .leftJoin('projects', 'users.id', 'projects.user_id')
  .select('users.*', 'projects.name as project_name');

// Or: Multiple queries with Promise.all()
const [users, projects] = await Promise.all([
  db('users'),
  db('projects').where('user_id', userId)
]);
```

### Caching with Redis

```javascript
import redis from 'redis';

const cacheKey = `user:${userId}:profile`;
const ttl = 3600;  // 1 hour

// Check cache first
let user = await redis.get(cacheKey);
if (user) return JSON.parse(user);

// Cache miss: fetch from DB
user = await db('users').where('id', userId).first();

// Store in cache
await redis.setEx(cacheKey, ttl, JSON.stringify(user));

return user;
```

### Request Timeout

Calls to qiskit-runner go through `callRunner()` (`src/services/qiskitRunner.js`): `fetch` with an `AbortController` that fires on `timeoutMs` (8 s extract, 25 s analysis) or when the client disconnects (`res.on('close')`).

### Rate Limiting

`src/middleware/rateLimit.js`, `express-rate-limit` 7.5.0, in memory (single instance): `/extract` 300 requests/min; `/simulate`, `/statevector`, `/noise`, `/optimize` share 30 requests/min. Keyed by Keycloak `sub`, falling back to the client IP. Over the limit: `429 RATE_LIMITED` with `Retry-After`.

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
qiskit-runner runs the code in a sandboxed subprocess (isolated container)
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
Backend validates token with Keycloak's public key
    ↓
Backend extracts user ID from token
    ↓
Backend checks user exists in DB (create if first login)
    ↓
Allow request to proceed
```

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
  
Caching:
  First request → Query database → Store result in Redis
  Next request → Return from Redis (faster)
  TTL expires → Cache invalidated
```

---

## 📚 Related Documentation

- **README.md** — User-facing documentation
- **CONTRIBUTING.md** — Contribution guidelines
- Parent directory:
  - **API_DOCUMENTATION.md** — Complete API reference
  - **ARCHITECTURE.md** — System-wide architecture
  - **DEPLOYMENT.md** — Deployment procedures

---

**Last Updated**: 2026-11-07  
**Status**: Current
