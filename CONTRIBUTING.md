# Contributing to QUANTUM STUDIO Backend

Thank you for your interest in contributing to QUANTUM STUDIO Backend! This document provides guidelines for contributing to the Node.js/Express API server.

---

## 🎯 Getting Started

### 1. Fork and Clone

```bash
git clone https://github.com/your-username/quantum-studio-backend.git
cd quantum-studio-backend
```

### 2. Create Feature Branch

```bash
git checkout -b feature/your-feature-name
```

### 3. Set Up Development Environment

You need **Node.js 20 LTS or newer** (enforced by `engines` in `package.json`), Git, and Docker with Compose v2. The first-time setup (secrets, containers, database, Keycloak realm and client) is described step by step in the [README, Getting Started](README.md#-getting-started); follow it once, then:

```bash
npm install
cp .env.example .env     # then replace every `change-me` (see the README)
docker compose up -d     # PostgreSQL, Redis, Keycloak (127.0.0.1 only)
docker compose --profile qiskit up -d qiskit-runner
npm run migrate:latest   # Run migrations
npm start                # Start the API (there is no `npm run dev` / auto-reload)
```

Restart `npm start` after code or `.env` changes.

### 4. Verify Setup

```bash
curl http://localhost:3000/health
# Response: {"status":"ok","timestamp":"...","timeouts":{"extractMs":8000,"analyzeMs":25000}}
curl http://localhost:5001/health
# Response: {"status":"ok","qiskit":"2.6.2","python":"3.12.16","pool":{...},"limits":{"execTimeoutS":5,"analyzeTimeoutS":20,"threads":1}}
```

> The qiskit-runner executes arbitrary Python code. Keep it bound to `127.0.0.1` (the default in `docker-compose.yml`) and never expose it to a network.

---

## 📝 Code Standards

### JavaScript/Node.js

- **Module System**: ES Modules (import/export)
- **Async**: Use async/await, avoid callbacks
- **Naming**: camelCase for functions/variables, UPPER_CASE for constants
- **Imports**: Group by type (node, external, local)

**Example**:

```javascript
// Bad
const express = require('express');
const userService = require('./services/UserService.js');

router.get('/users', (req, res) => {
  userService.getUsers().then(users => {
    res.json(users);
  }).catch(err => {
    res.status(500).json({ error: err });
  });
});

// Good
import express from 'express';
import { UserService } from './services/UserService.js';

const router = express.Router();

router.get('/users', async (req, res, next) => {
  try {
    const users = await userService.getUsers();
    res.json(users);
  } catch (err) {
    next(err);  // Pass to error handler
  }
});
```

### Error Handling

Use custom AppError class:

```javascript
import { AppError } from '../middleware/errorHandler.js';

// Throw errors with message, HTTP status and (optionally) a machine-readable code
throw new AppError('User not found', 404);
throw new AppError('`code` is required', 400, 'VALIDATION_ERROR');

// The global error handler (src/middleware/errorHandler.js) formats the response:
// 4xx -> { "status": "fail",  "error": "User not found", "code": "..." }
// 5xx -> { "status": "error", "error": "...",            "code": "..." }
// `code` is present only when the error carries one.
```

Wrap async route handlers in `catchAsync(...)` so rejected promises reach the error handler. Authentication failures are different: `keycloak-connect` answers a missing or invalid token with a plain-text **403** ("Access denied"), not a JSON error.

### Database Operations

Use Knex.js query builder:

```javascript
// Good - Using Knex
async function getUser(userId) {
  const user = await db('users')
    .where('id', userId)
    .first();
  
  if (!user) throw new AppError('User not found', 404);
  return user;
}

// Bad - Raw SQL
const user = await db.raw(`SELECT * FROM users WHERE id = ?`, [userId]);
```

### Environment Variables

Never hardcode secrets or deployment-specific values; read them from `process.env` and add every new variable to `.env.example` (with a placeholder, never a real value):

```javascript
// Good
const runnerUrl = process.env.QISKIT_RUNNER_URL || 'http://localhost:5001';

// Bad
const secret = 'hardcoded-secret-key';
```

Users' AI provider keys (e.g. Gemini) are **not** environment variables: each user stores their own through the API-keys endpoints, and the backend keeps them encrypted in the database (AES-256-GCM, using `ENCRYPTION_KEY`).

### Logging

Use console for development:

```javascript
console.log('User created:', userId);
console.warn('Deprecated endpoint used');
console.error('Database connection failed:', error);
```

---

## 📂 Project Organization

### Adding a New Route

#### Step 1: Create Route File

```javascript
// src/routes/myFeature.js
import express from 'express';
import { protect } from '../middleware/auth.js';
import { ensureUser } from '../middleware/ensureUser.js';
import { catchAsync, AppError } from '../middleware/errorHandler.js';
import db from '../config/db.js';

const router = express.Router();

/**
 * GET /api/my-feature/data
 * Requires authentication
 * Returns feature data for authenticated user
 */
router.get('/data', protect, ensureUser, catchAsync(async (req, res) => {
  // ensureUser attaches the local users row as req.localUser
  const data = await db('my_table')
    .where('user_id', req.localUser.id)
    .select();

  res.json({ success: true, data });
}));

/**
 * POST /api/my-feature/create
 * Creates new feature record
 */
router.post('/create', protect, ensureUser, catchAsync(async (req, res) => {
  const { name } = req.body;

  // Validate
  if (!name) throw new AppError('Name is required', 400, 'VALIDATION_ERROR');

  // Create (Postgres: use returning())
  const [row] = await db('my_table')
    .insert({ user_id: req.localUser.id, name })
    .returning(['id', 'name']);

  res.status(201).json(row);
}));

export default router;
```

#### Step 2: Mount in index.js

```javascript
import myFeatureRouter from './routes/myFeature.js';

// Mount route
app.use('/api/my-feature', myFeatureRouter);
```

#### Step 3: Test Endpoints

```bash
# Get data
curl -H "Authorization: Bearer $TOKEN" \
  http://localhost:3000/api/my-feature/data

# Create
curl -X POST http://localhost:3000/api/my-feature/create \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"Test"}'
```

### Adding a Service

Services encapsulate business logic:

```javascript
// src/services/MyService.js
export class MyService {
  constructor(db) {
    this.db = db;
  }

  async doSomething(param) {
    const result = await this.db('table').where('id', param);
    if (!result) throw new Error('Not found');
    return result;
  }
}
```

Register in route:

```javascript
import { MyService } from '../services/MyService.js';

const myService = new MyService(db);

router.get('/data', async (req, res, next) => {
  try {
    const result = await myService.doSomething(param);
    res.json(result);
  } catch (error) {
    next(error);
  }
});
```

### Adding a Database Migration

```bash
# Create migration file (no npm script exists for this; call knex through node)
node node_modules/knex/bin/cli.js migrate:make create_my_table

# Edit the generated file in src/models/migrations/ (knex prefixes it with a timestamp)
```

**Migration Template**:

```javascript
/**
 * @param { import("knex").Knex } knex
 */
export async function up(knex) {
  return knex.schema.createTable('my_table', (table) => {
    table.uuid('id').primary().defaultTo(knex.raw('gen_random_uuid()'));
    table.uuid('user_id').notNullable().references('users.id');
    table.string('name').notNullable();
    table.text('description');
    table.timestamp('created_at').defaultTo(knex.fn.now());
    table.timestamp('updated_at').defaultTo(knex.fn.now());
    table.boolean('is_deleted').defaultTo(false);
    
    // Index for queries
    table.index('user_id');
  });
}

/**
 * @param { import("knex").Knex } knex
 */
export async function down(knex) {
  return knex.schema.dropTable('my_table');
}
```

Run and inspect migrations:

```bash
npm run migrate:latest   # apply pending migrations
npm run migrate:status   # list applied / pending
npm run migrate:rollback # undo the last batch
```

---

## 🧪 Testing

### Manual Testing

Test endpoints using cURL or Postman:

```bash
# Health check (no auth)
curl http://localhost:3000/health

# Protected endpoint (requires JWT token)
curl -H "Authorization: Bearer $JWT_TOKEN" \
  http://localhost:3000/api/users/me

# POST with data (the analyze endpoints are simulate, statevector, noise and optimize)
curl -X POST http://localhost:3000/api/circuit/extract \
  -H "Authorization: Bearer $JWT_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"code":"from qiskit import QuantumCircuit\nqc = QuantumCircuit(2)\nqc.h(0)"}'
```

To get `$JWT_TOKEN`, sign in from the VS Code extension; the token is returned to it by `/api/auth/callback`.

### Automated Tests

`npm test` runs the test files in `test/` with Node's built-in test runner (Node 20+); none needs Docker. `test/analytics.test.js` (V2-T) runs the real keycloak-connect middleware against a JWKS made in the test and proves `POST /api/analytics` rejects unauthenticated, forged, expired and `?error=login_required` requests without writing anything. `test/runtime-config.test.js` (V2-T) covers the timeout and pacing knobs (defaults, validation, the start-up line, the layering warning). `test/agent.test.js` covers Agent mode and the Gemini client. `test/auth.test.js` exercises the sign-in token flow (`src/routes/authFlow.js`: redirect validation, single-use state, one-time code exchange, refresh, logout, no secrets in logs) against a fake Keycloak and a fake Redis. `test/circuit-routes.test.js` (V2-F4) runs the real `/api/circuit` router against a fake runner and a stubbed `protect`: `parameterValues` on every analysis route, the `/observable`, `/sweep` and `/equivalence` validation and payloads, and the runner's `UNBOUND_PARAMETERS` / 422 errors passing through. Other routes have no automated tests yet.

**New knobs**: an environment variable the API reads goes in `src/config/runtime.js` (`RUNTIME_KNOBS`: default, minimum, maximum), `.env.example` (commented out, with its default and range) and the README's "Timeouts and pacing" table; a timeout must also respect runner < API < extension.

The runner has seven test files. `qiskit-runner/test_hardening.py` (V2-T) covers the thread cap (quota parsing, overrides), the pids headroom, the stray-process finder, `/health` `limits` and which lane each job forks from. `qiskit-runner/test_forkbomb.py` (V2-T, **slow**, ~2 min) runs on the **host** instead (Docker + Python 3, standard library only): it starts a throwaway container with the compose limits, fork-bombs it (plain and `setsid`), checks that other requests get `503 RUNNER_BUSY` or succeed and that the pool recovers, then removes the container: `python3 qiskit-runner/test_forkbomb.py [--image TAG] [--src qiskit-runner]`. Never point it at the live runner. `qiskit-runner/test_devices.py` (V2-F5) covers the fake-device target (the device list, routing and the self-check on a 127-qubit chip, the limits, the map data, `GET /devices`; it runs with `--network none` to show that nothing needs the network); `qiskit-runner/test_diagnostics.py` covers the quantum diagnostics (every rule, `bodyLines`, runtime-error lines); `qiskit-runner/test_inspect.py` covers the State Inspector (`/inspect`: steps, the stop rule, limits, parameters, and every step of random circuits against `Statevector` and `partial_trace`); `qiskit-runner/test_parameters.py` covers parameters, `/observable` and `/sweep` (binding on every op, both observable syntaxes, qubit order, measurement stripping, sweep limits, the HTTP layer, and random circuits against `Statevector.expectation_value`); `qiskit-runner/test_equivalence.py` covers `/equivalence` and the Optimize self-check (V2-F6: stripping, limits, parameters, the layout proof on routed circuits against `Operator.from_circuit`, random circuits at every Optimize level). Run them in the runner image, with the source mounted:

```bash
docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
  quantum-studio-backend-qiskit-runner /runner/test_diagnostics.py
docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
  quantum-studio-backend-qiskit-runner /runner/test_inspect.py
docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
  quantum-studio-backend-qiskit-runner /runner/test_parameters.py
docker run --rm -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
  quantum-studio-backend-qiskit-runner /runner/test_equivalence.py
docker run --rm --network none -v "$PWD/qiskit-runner":/runner:ro --entrypoint python \
  quantum-studio-backend-qiskit-runner /runner/test_devices.py
```

A new runner module must also be added to the `COPY` line of `qiskit-runner/Dockerfile` (the image only contains the files listed there).

### Adding a Diagnostics Rule

The runner's quantum lint rules live in `qiskit-runner/diagnostics.py` (see "Diagnostics" in BACKEND_ARCHITECTURE.md). A rule is one function plus its test cases:

1. In `diagnostics.py`, write a function that takes `ctx` and register it. A stable kebab-case id and a severity (`error`, `warning` or `info`) are part of the API, so choose them with care:

   ```python
   @rule("my-rule", "warning")
   def my_rule(ctx):
       # ctx.walk_flat(): every plain operation in program order
       # ctx.flow(state, on_op, on_read=None, merge=None): state machine that follows if/else/loops
       # each node: name, qubits, clbits (indices in the outer circuit), line, reads, scope
       for node in ctx.walk_flat():
           if node.name == "h" and ...:
               ctx.report(node.line, f"{ctx.qname(node.qubits[0])} ...", node.qubits)
   ```

   Keep it linear in the number of instructions, the message plain English and at most about 80 characters, and anchor circuit-wide findings on `ctx.creation_line`. Prefer a rule that is silent when unsure: a false positive costs more trust than a missed warning.
2. In `test_diagnostics.py`, add cases to `CASES` as `(rule id, label, source, expected)`. Include at least one program that triggers the rule and one that must not (the file fails if a registered rule lacks either), and cover control flow if the rule is order-dependent (an `if_test` feed-forward, a `for_loop`, a nested block).
3. Run the tests as above, then document the id in BACKEND_ARCHITECTURE.md and in the description of the `quantumStudio.diagnostics.disabledRules` setting in the extension's `package.json`.

### Testing Checklist

Before committing:

- [ ] Endpoint returns correct HTTP status
- [ ] Response format matches API spec
- [ ] Auth is enforced (a request without a valid token gets 403)
- [ ] Error messages are helpful
- [ ] Database changes are saved correctly
- [ ] No sensitive data in logs
- [ ] No console errors

---

## 🔍 Code Review Checklist

### Before Committing

```bash
# Test manually
curl http://localhost:3000/health

# Review database migrations
git diff src/models/migrations/
```

### Commit Message Format

```
type(scope): description

body (optional)

footer (optional)
```

> Lint is not configured: there is no `lint` script or ESLint config in this repository, so there is nothing to run before committing.

**Types**: feat, fix, docs, refactor, test, chore  
**Scope**: Component affected (auth, circuit, ai, user, db)

**Examples**:

```
feat(circuit): add circuit extraction endpoint

fix(auth): properly validate JWT expiration

docs(readme): add setup instructions

chore(deps): update express to 5.2.1
```

---

## 🔄 Pull Request Process

### 1. Create Feature Branch

```bash
git checkout -b feature/my-feature
```

### 2. Make Changes

- Write clean, well-commented code
- Follow code standards above
- Add tests if applicable
- Update documentation

### 3. Test Thoroughly

```bash
# Start server
npm start

# In another terminal, test endpoints
curl http://localhost:3000/health
```

### 4. Commit Changes

```bash
git add src/routes/myFeature.js src/models/migrations/...
git commit -m "feat(myFeature): add new endpoint"
```

### 5. Push to Fork

```bash
git push origin feature/my-feature
```

### 6. Open Pull Request

- Title: Clear description
- Description: What, why, how
- Link related issues
- Include testing steps

**PR Template**:

```markdown
## Description
Brief summary of changes

## Type
- [ ] Feature
- [ ] Bug Fix
- [ ] Documentation
- [ ] Refactoring

## Testing
Steps to test:
1. Start server with `npm start`
2. Call endpoint with `curl ...`
3. Verify response includes X

## Checklist
- [ ] Code follows style guidelines
- [ ] Database migrations included
- [ ] Tests pass
- [ ] No breaking changes
- [ ] Documentation updated
```

### 7. Address Review Comments

- Respond to all comments
- Make requested changes
- Re-request review

### 8. Maintainer Merges

Once approved, maintainer merges PR.

---

## 🐛 Bug Reports

### Report Format

**Title**: Concise bug description  
**Environment**: Node/npm versions, OS  
**Reproduction Steps**: Detailed steps  
**Expected Behavior**: What should happen  
**Actual Behavior**: What actually happened  
**Logs**: Error messages from console  

**Example**:

```
Title: Circuit extraction fails for multi-qubit circuits

Environment:
- Node 20.x
- npm 10.x
- Docker 27 / Compose v2
- Backend 1.0.0

Reproduction:
1. Call POST /api/circuit/extract
2. Send code with 10-qubit circuit
3. Wait for response

Expected: Returns circuit metadata

Actual: Returns 500 error

Logs:
error: Circuit extraction timed out
```

---

## 💡 Feature Requests

### Request Format

**Title**: Feature description  
**Problem**: What issue does it solve  
**Solution**: How should it work  
**Alternatives**: Other options  
**Context**: Use cases, examples

**Example**:

```
Title: Support Cirq circuits in addition to Qiskit

Problem: Only Qiskit circuits are supported; Cirq users can't extract circuits

Solution:
- Detect Cirq imports in code
- Support Cirq circuit format
- Return metadata same as Qiskit

Context: Many researchers use Cirq for VQE and QAOA
```

---

## 📚 Documentation

### Update Documentation When

- Adding/removing endpoints
- Changing environment variables
- Adding database tables
- Modifying API response format
- Changing authentication flow

### Files to Update

- **README.md**: Features, setup, API endpoints
- **This file**: Contribution guidelines
- **Code comments**: Complex logic, edge cases
- **JSDoc**: Function/method documentation

### JSDoc Format

```javascript
/**
 * Extract quantum circuits from Python code
 * 
 * @param {string} code - Python source code
 * @returns {Promise<{success: boolean, circuits: Array}>}
 * @throws {AppError} If extraction fails or times out
 * 
 * @example
 * const result = await extractCircuits('from qiskit import QuantumCircuit');
 * if (result.success) {
 *   console.log('Circuits:', result.circuits);
 * }
 */
async function extractCircuits(code) {
  // Implementation
}
```

---

## 🎓 Learning Resources

### Node.js & Express

- [Express.js Guide](https://expressjs.com/)
- [Node.js Best Practices](https://github.com/goldbergyoni/nodebestpractices)
- [Async/Await Guide](https://developer.mozilla.org/en-US/docs/Learn/JavaScript/Asynchronous/Promises)

### Database (PostgreSQL + Knex)

- [Knex.js Documentation](http://knexjs.org/)
- [PostgreSQL Documentation](https://www.postgresql.org/docs/)
- [Database Migrations](http://knexjs.org/#Migrations)

### Authentication (Keycloak)

- [Keycloak Documentation](https://www.keycloak.org/documentation)
- [keycloak-connect Guide](https://github.com/keycloak/keycloak-nodejs-connect)
- [OIDC Protocol](https://openid.net/specs/openid-connect-core-1_0.html)

### Security

- [OWASP API Security](https://owasp.org/www-project-api-security/)
- [Node.js Security Best Practices](https://nodejs.org/en/docs/guides/security/)

---

## ⚡ Quick Commands Reference

```bash
# Development
npm install              # Install dependencies
npm start                # Start the API (no dev/auto-reload script)

# Database
npm run migrate:latest   # Run all pending migrations
npm run migrate:rollback # Roll back the last batch
npm run migrate:status   # Check migration status
node node_modules/knex/bin/cli.js migrate:make NAME  # Create new migration

# Services (Docker)
docker compose up -d                                  # PostgreSQL, Redis, Keycloak
docker compose --profile qiskit up -d qiskit-runner   # Qiskit runner

# Not available yet
# npm run lint / npm run test: no lint config and no tests exist

# Cleanup
rm -rf node_modules/     # Remove dependencies
npm cache clean --force  # Clean npm cache
```

---

## 🤝 Code of Conduct

- Be respectful and inclusive
- Assume good intent
- Provide constructive feedback
- Report inappropriate behavior to maintainers

---

## ❓ Questions?

- Read the README.md
- Check parent directory documentation
- Open a GitHub discussion
- Contact maintainers

---

Thank you for contributing! 🎉

**Last Updated**: 2026-11-08
