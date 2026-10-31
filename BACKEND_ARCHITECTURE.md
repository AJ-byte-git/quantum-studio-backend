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

**Document Version**: 1.0  
**Last Updated**: 2026-09-26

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
│    │  ├─ JSON Parser                                     │
│    │  ├─ Session Handler                                 │
│    │  ├─ Keycloak Auth                                   │
│    │  └─ Error Handler (global)                          │
│    │                                                       │
│    └─ Routes (mounted in order)                          │
│       ├─ /api/auth/* (Auth routes)                       │
│       ├─ /api/quantum/* (Circuit extraction)             │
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
│    ├─ Encryption (AES-256-GCM)                           │
│    └─ Route-specific services                            │
│                                                            │
│  Middleware (Cross-cutting concerns)                     │
│    ├─ errorHandler (Global error catching)              │
│    ├─ auth.js (Custom auth logic)                        │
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

### Circuit Extraction (`/api/quantum/*`)

**File**: `src/routes/circuit.js`

```
POST   /api/quantum/extract-circuit (protected)
```

**Flow**:

```
Frontend sends: { code: '...' }
    ↓
Backend validates code present
    ↓
Backend forwards to qiskit-runner (port 5000)
    ↓
qiskit-runner executes Python code
    ├─ Extract QuantumCircuit objects
    ├─ Calculate metrics
    └─ Return JSON
    ↓
Backend parses response
    ↓
Backend returns { success, circuits[], error }
    ↓
Frontend displays circuits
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

```javascript
// src/middleware/errorHandler.js

app.use((error, req, res, next) => {
  // Extract code and message
  const statusCode = error.statusCode || 500;
  const message = error.message || 'Internal Server Error';
  
  // Log
  console.error(`[${statusCode}] ${message}`, error);
  
  // Respond
  res.status(statusCode).json({
    status: statusCode,
    message,
    timestamp: new Date().toISOString()
  });
});
```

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

Set timeouts on external service calls:

```javascript
const response = await axios.post(
  `${qiskitRunnerUrl}/extract-circuit`,
  { code },
  { timeout: 5000 }  // 5 second timeout
);
```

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
Backend receives circuit extraction request
    ↓
Backend forwards to qiskit-runner:
  POST http://qiskit-runner:5000/extract-circuit
    ↓
qiskit-runner processes (isolated container)
    ↓
Returns JSON with circuit metadata
    ↓
Backend returns to frontend
```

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

**Last Updated**: 2026-09-26  
**Status**: Current
