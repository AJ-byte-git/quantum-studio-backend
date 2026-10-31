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

```bash
npm install
cp .env.example .env  # Configure environment
npm run migrate:latest  # Run migrations
npm run dev  # Start development server
```

### 4. Verify Setup

```bash
curl http://localhost:3000/health
# Response: {"status":"ok","timestamp":"..."}
```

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

// Throw errors with code and message
throw new AppError('User not found', 404);
throw new AppError('Unauthorized', 401);

// Global error handler catches and formats response
// { status: 404, message: 'User not found', timestamp: '...' }
```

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

Always use for sensitive data:

```javascript
// Good
const apiKey = process.env.GEMINI_API_KEY;
if (!apiKey) throw new Error('Missing GEMINI_API_KEY');

// Bad
const apiKey = 'hardcoded-secret-key';
```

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
import { keycloak } from '../config/keycloak.js';
import { AppError } from '../middleware/errorHandler.js';

const router = express.Router();

/**
 * GET /api/my-feature/data
 * Requires authentication
 * Returns feature data for authenticated user
 */
router.get('/data', keycloak.protect(), async (req, res, next) => {
  try {
    const userId = req.kauth.grant.access_token.content.sub;
    
    // Fetch data
    const data = await db('my_table')
      .where('user_id', userId)
      .select();
    
    res.json({ success: true, data });
  } catch (error) {
    next(error);  // Pass to error handler
  }
});

/**
 * POST /api/my-feature/create
 * Creates new feature record
 */
router.post('/create', keycloak.protect(), async (req, res, next) => {
  try {
    const { name } = req.body;
    const userId = req.kauth.grant.access_token.content.sub;
    
    // Validate
    if (!name) throw new AppError('Name is required', 400);
    
    // Create
    const [id] = await db('my_table').insert({
      user_id: userId,
      name,
      created_at: new Date()
    });
    
    res.status(201).json({ id, name });
  } catch (error) {
    next(error);
  }
});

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
# Create migration file
npx knex migrate:make create_my_table

# Edit: src/models/migrations/YYYYMMDD_create_my_table.js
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

Run migration:

```bash
npm run migrate:latest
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
  http://localhost:3000/api/users/profile

# POST with data
curl -X POST http://localhost:3000/api/quantum/extract-circuit \
  -H "Authorization: Bearer $JWT_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"code":"from qiskit import QuantumCircuit"}'
```

### Automated Tests (When Implemented)

```bash
npm run test
```

### Testing Checklist

Before committing:

- [ ] Endpoint returns correct HTTP status
- [ ] Response format matches API spec
- [ ] Auth is enforced (401 without token)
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

# Check code style (linting when implemented)
npm run lint

# Review database migrations
git diff src/models/migrations/
```

### Commit Message Format

```
type(scope): description

body (optional)

footer (optional)
```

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
npm run dev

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
1. Start server with `npm run dev`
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
- Node 18.x
- npm 9.x
- PostgreSQL 14
- Backend 1.0.0

Reproduction:
1. Call POST /api/quantum/extract-circuit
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
npm run dev              # Start dev server (nodemon)
npm run start            # Start production server

# Database
npm run migrate:latest   # Run all pending migrations
npm run migrate:rollback # Rollback last migration
npm run migrate:status   # Check migration status
npx knex migrate:make NAME  # Create new migration

# Testing
npm run test             # Run tests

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

**Last Updated**: 2026-09-26
