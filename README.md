# Quantum Studio — Backend API

Backend API for the Quantum Studio VS Code extension. A Node.js/Express server that handles authentication (Keycloak), circuit extraction (qiskit-runner), user progress tracking (PostgreSQL), AI chat integration (Google Gemini), and session management (Redis).

**Status**: Active Development  
**Latest Version**: 1.0.0  
**Node.js**: 18 LTS or later  
**Database**: PostgreSQL 12+  
**Cache**: Redis 7+

---

## 📋 Table of Contents

1. [Overview](#overview)
2. [Features](#features)
3. [Architecture](#architecture)
4. [Getting Started](#getting-started)
5. [Development](#development)
6. [API Endpoints](#api-endpoints)
7. [Database](#database)
8. [Configuration](#configuration)
9. [Deployment](#deployment)
10. [Troubleshooting](#troubleshooting)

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
- Secure token storage and refresh handling

### Circuit Extraction
- Proxy endpoint to qiskit-runner container
- Supports Qiskit 1.0+ circuits
- Extracts metadata: qubit count, gate count, QASM representation
- Error handling for invalid code, timeouts, missing dependencies

### AI Chat Integration
- Context-aware Gemini chat proxy
- Includes code context, current circuit, learning level
- Socratic mode for guided learning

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

### Prerequisites

- **Node.js**: 18 LTS or later
- **npm**: 9.0+
- **PostgreSQL**: 12 or later
- **Redis**: 7 or later
- **Docker** (optional, for qiskit-runner)
- **Keycloak**: 20+

### Installation

#### 1. Clone Repository

```bash
git clone https://github.com/your-org/quantum-studio-backend.git
cd quantum-studio-backend
```

#### 2. Install Dependencies

```bash
npm install
```

#### 3. Configure Environment

Create `.env` file:

```bash
# Server
PORT=3000
NODE_ENV=development

# Database
DATABASE_URL=postgresql://user:password@localhost:5432/quantumstudio
# Or individual components:
DB_HOST=localhost
DB_USER=quantumstudio
DB_PASSWORD=dev_password
DB_NAME=quantumstudio
DB_PORT=5432

# Redis
REDIS_URL=redis://localhost:6379

# Keycloak
KEYCLOAK_URL=http://localhost:8080/auth
KEYCLOAK_REALM=quantumstudio
KEYCLOAK_CLIENT_ID=quantum-studio-backend
KEYCLOAK_CLIENT_SECRET=your-secret-here

# Encryption
ENCRYPTION_KEY=your-32-character-encryption-key-here

# Gemini AI
GEMINI_API_KEY=your-gemini-api-key

# qiskit-runner
QISKIT_RUNNER_URL=http://localhost:5000
```

#### 4. Setup Database

```bash
npm run migrate:latest
```

#### 5. Start Server

```bash
# Development
npm run dev

# Production
npm run start
```

#### 6. Verify Health

```bash
curl http://localhost:3000/health
# Response: {"status":"ok","timestamp":"..."}
```

---

## 💻 Development

### Commands

```bash
npm install              # Install dependencies
npm run dev              # Start dev server
npm run start            # Start production server
npm run migrate:latest   # Run all pending migrations
npm run migrate:rollback # Rollback last migration
```

### Project Structure

```
quantum-studio-backend/
├── src/
│   ├── index.js                    # Entry point
│   ├── config/
│   │   ├── keycloak.js             # Keycloak + session setup
│   │   └── database.js             # Knex connection
│   ├── middleware/
│   │   ├── errorHandler.js         # Global error handling
│   │   └── auth.js                 # Auth helpers
│   ├── routes/
│   │   ├── auth.js                 # Authentication
│   │   ├── circuit.js              # Circuit extraction
│   │   ├── ai.js                   # AI chat
│   │   ├── users.js                # User management
│   │   ├── apiKeys.js              # API key storage
│   │   ├── practice.js             # Exercise tracking
│   │   ├── progress.js             # Progress sync
│   │   ├── projects.js             # Project management
│   │   ├── challenges.js           # Daily challenges
│   │   └── analytics.js            # Usage analytics
│   ├── services/
│   │   ├── UserService.js          # User CRUD
│   │   └── Encryption.js           # AES-256-GCM
│   └── models/
│       └── migrations/             # Knex migrations
├── qiskit-runner/                  # Docker container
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
| `/api/auth/login` | GET | No | Initiate Keycloak login |
| `/api/auth/callback` | GET | No | OAuth2 callback |
| `/api/auth/logout` | GET | No | Logout + Keycloak redirect |
| `/api/auth/me` | GET | JWT | Get current user profile |

### Circuit Extraction

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/circuit/extract` | POST | JWT | Extract circuits from Python code |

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
| `/api/ai/chat` | POST | JWT | Send message to Gemini |

### User Management

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/users/profile` | GET/PUT | JWT | Get or update profile |
| `/api/users/settings` | GET/PUT | JWT | Get or update settings |

### API Keys

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/api-keys` | GET | JWT | List stored keys |
| `/api/api-keys` | POST | JWT | Store new key (encrypted) |
| `/api/api-keys/:id` | DELETE | JWT | Delete key |

### Progress & Practice

| Endpoint | Method | Auth | Purpose |
|----------|--------|------|---------|
| `/api/practice` | POST/GET | JWT | Submit attempt / get history |
| `/api/progress/lessons` | GET | JWT | Get lesson progress |
| `/api/challenges/daily` | GET | JWT | Get daily challenge |

---

## 🗄️ Database

### Key Tables

```sql
-- Core user records synced from Keycloak
CREATE TABLE users (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  keycloak_id VARCHAR(255) UNIQUE NOT NULL,
  email VARCHAR(255),
  display_name VARCHAR(255),
  created_at TIMESTAMP DEFAULT NOW(),
  is_deleted BOOLEAN DEFAULT FALSE
);

-- AES-256-GCM encrypted API keys
CREATE TABLE api_keys (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES users(id),
  provider VARCHAR(50) NOT NULL,
  encrypted_key TEXT NOT NULL,
  model VARCHAR(100),
  created_at TIMESTAMP DEFAULT NOW(),
  is_deleted BOOLEAN DEFAULT FALSE
);

-- Exercise submission history
CREATE TABLE practice_attempts (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES users(id),
  exercise_id VARCHAR(255) NOT NULL,
  domain_id VARCHAR(100),
  success BOOLEAN,
  created_at TIMESTAMP DEFAULT NOW()
);

-- Lesson completion progress
CREATE TABLE progress_learn (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id UUID NOT NULL REFERENCES users(id),
  domain_id VARCHAR(100) NOT NULL,
  lesson_id VARCHAR(255) NOT NULL,
  completed_at TIMESTAMP DEFAULT NOW(),
  UNIQUE(user_id, domain_id, lesson_id)
);
```

### Migrations

```bash
npm run migrate:latest   # Run pending
npm run migrate:rollback # Rollback last
npx knex migrate:status  # Check status
```

---

## ⚙️ Configuration

### Required Environment Variables

| Variable | Purpose |
|----------|---------|
| `DATABASE_URL` or `DB_HOST` | PostgreSQL connection |
| `REDIS_URL` | Redis connection |
| `KEYCLOAK_URL` | Keycloak server URL |
| `KEYCLOAK_REALM` | Keycloak realm name |
| `KEYCLOAK_CLIENT_ID` | OAuth2 client ID |
| `ENCRYPTION_KEY` | 32-char AES-256 key |

---

## 🚀 Deployment

### Docker Compose (Development)

```bash
docker-compose up
```

Starts: PostgreSQL, Redis, Backend (port 3000), qiskit-runner (port 5000), Keycloak (port 8080).

---

## 🐛 Troubleshooting

### Database Connection Failed
Check `DATABASE_URL` in `.env` and confirm PostgreSQL is running.

### Keycloak Authentication Failed
Verify `KEYCLOAK_CLIENT_ID` and `KEYCLOAK_CLIENT_SECRET` match Keycloak admin console.

### Circuit Extraction Unavailable
Check qiskit-runner: `curl http://localhost:5000/health` and verify `QISKIT_RUNNER_URL`.

### Encryption Key Invalid
Generate a 32-char key: `node -e "console.log(require('crypto').randomBytes(16).toString('hex'))"`

---

## 📚 Related Documentation

- `CONTRIBUTING.md` — Contribution guidelines
- `BACKEND_ARCHITECTURE.md` — Architecture deep-dive
- `../quantum-studio/README.md` — Frontend extension

---

## 📞 Support

Contact: `support@quantumstudio.dev`

---

## 📄 License

[Specify your license here]

---

**Last Updated**: 2026-09-26  
**Status**: Active Development
