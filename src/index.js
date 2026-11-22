import 'dotenv/config';
import express from "express";
import cors from "cors";
import { sessionMiddleware, keycloak, connectRedis } from "./config/keycloak.js";
import { errorHandler, AppError } from "./middleware/errorHandler.js";
import authRouter from "./routes/auth.js";
import projectsRouter from "./routes/projects.js";
import usersRouter from "./routes/users.js";

import apiKeysRouter from "./routes/apiKeys.js";
import analyticsRouter from "./routes/analytics.js";
import practiceRouter from "./routes/practice.js";
import progressRouter from "./routes/progress.js";
import challengesRouter from "./routes/challenges.js";
import aiRouter from './routes/ai.js';
import circuitRouter from './routes/circuit.js';
import { validateRuntimeConfig, describeRuntimeConfig, checkRunnerLayering } from './config/runtime.js';

const app = express();
const PORT = process.env.PORT || 3000;
// Bind to loopback by default so the API is not reachable from the network.
// Set HOST=0.0.0.0 only when the API runs inside a container.
const HOST = process.env.HOST || '127.0.0.1';

// ── Core middleware ──
// CORS is OFF by default: the VS Code extension calls the API from Node (no Origin header)
// and login is a browser navigation, so neither needs CORS. Set CORS_ORIGINS to a
// comma-separated allowlist (e.g. "http://localhost:5173,https://app.example.com")
// only if a browser app must call the API directly.
const corsOrigins = (process.env.CORS_ORIGINS || '')
  .split(',')
  .map((o) => o.trim())
  .filter(Boolean);
if (corsOrigins.length > 0) {
  app.use(cors({ origin: corsOrigins, credentials: true }));
}
// Circuit routes accept up to 100,000 characters of code (spec §12.8), which can
// exceed the default 100kb once JSON-escaped. Must come before the global parser.
app.use('/api/circuit', express.json({ limit: '1mb' }));
// Auth bodies are a code or a token (a few KB at most).
app.use('/api/auth', express.json({ limit: '16kb' }));
// /api/ai (V2-F7): Agent mode sends the whole active file (up to 100,000 characters, like /api/circuit), and
// POST /api/ai/models carries a raw API key. A malformed body's parse error can quote the body, so it is replaced
// by a fixed message before the error handler logs or returns it.
const aiJson = express.json({ limit: '1mb' });
app.use('/api/ai', (req, res, next) => aiJson(req, res, (err) => {
  if (err && err.type === 'entity.parse.failed') {
    return next(Object.assign(new Error('Malformed JSON in the request body.'), { type: err.type, status: 400 }));
  }
  next(err);
}));
app.use(express.json());

// ── Boot sequence ──
async function start() {
  // 0. Validate Environment
  const requiredEnv = ['KEYCLOAK_URL', 'KEYCLOAK_REALM', 'KEYCLOAK_CLIENT_ID', 'ENCRYPTION_KEY', 'SESSION_SECRET', 'REDIS_URL'];
  const missing = requiredEnv.filter(k => !process.env[k]);
  if (!process.env.DATABASE_URL && !process.env.DB_HOST) {
    missing.push('DATABASE_URL or DB_HOST');
  }
  if (missing.length > 0) {
    throw new Error(`Missing critical environment variables: ${missing.join(', ')}`);
  }
  // Optional knobs (V2-T): timeouts and Gemini pacing; an invalid value stops the start.
  const runtime = validateRuntimeConfig();
  console.log(describeRuntimeConfig(runtime));

  // 1. Connect to Redis (sessions use it)
  await connectRedis();

  // 2. Session + Keycloak (must come before routes)
  app.use(sessionMiddleware);
  // keycloak-connect answers its `logout` path for every HTTP method with a browser redirect.
  // POST /api/auth/logout is the extension's back-channel logout (V2-AUTH), so it skips this
  // middleware; GET /api/auth/logout keeps the old behaviour.
  const keycloakMiddleware = express.Router().use(keycloak.middleware({ logout: '/api/auth/logout', admin: '/' }));
  app.use((req, res, next) =>
    req.method === 'POST' && req.path === '/api/auth/logout' ? next() : keycloakMiddleware(req, res, next));

  // ── Routes ──
  app.get("/", (_req, res) => {
    res.json({ message: "Quantum Studio Backend API is running", health: "/health" });
  });

  // Unauthenticated. `timeouts` (V2-T): the effective API → runner timeouts, so the extension can warn when
  // its own (quantumStudio.timeouts.*) are not longer (runner < API < extension).
  app.get("/health", (_req, res) => {
    res.json({
      status: "ok",
      timestamp: new Date().toISOString(),
      timeouts: { extractMs: runtime.extractTimeoutMs, analyzeMs: runtime.analyzeTimeoutMs },
    });
  });

  app.use("/api/auth", authRouter);
  app.use("/api/projects", projectsRouter);
  app.use("/api/users", usersRouter);

  app.use("/api/api-keys", apiKeysRouter);
  app.use("/api/analytics", analyticsRouter);
  app.use("/api/practice", practiceRouter);
  app.use("/api/progress", progressRouter);
  app.use("/api/challenges", challengesRouter);
  app.use("/api/ai", aiRouter);
  app.use("/api/circuit", circuitRouter);

  // ── Global error handler ──
  app.use(errorHandler);

  app.listen(PORT, HOST, () => {
    console.log(`[backend] Server running: http://${HOST}:${PORT}`);
    console.log(`[backend] Keycloak: ${process.env.KEYCLOAK_URL} (Realm: ${process.env.KEYCLOAK_REALM})`);
    // Runner < API: compare with the runner's own timeouts (its /health). Only logs; never blocks the start.
    checkRunnerLayering().catch(() => { });
  });
}

start().catch((err) => {
  console.error("[startup] Fatal error:", err.message);
  process.exit(1);
});
