import session from 'express-session';
import Keycloak from 'keycloak-connect';
import { createClient } from 'redis';
import { RedisStore } from 'connect-redis';

// ── Redis Client ────────────────────────────────────────────────
export const redisClient = createClient({
  url: process.env.REDIS_URL || 'redis://localhost:6379',
});

redisClient.on('error', (err) => console.error('[Redis] Client error:', err));
redisClient.on('connect', () => console.log('[Redis] Connected'));

// Connect async — call this before starting the server
export async function connectRedis() {
  if (!redisClient.isOpen) {
    await redisClient.connect();
  }
}

// ── Session Store (Redis-backed) ────────────────────────────────
const store = new RedisStore({ client: redisClient });

export const sessionMiddleware = session({
  // Required: src/index.js refuses to start without SESSION_SECRET.
  secret: process.env.SESSION_SECRET,
  resave: false,
  saveUninitialized: false,
  store,
  cookie: {
    secure: false,   // set true behind HTTPS
    httpOnly: true,
    maxAge: 1000 * 60 * 60 * 8, // 8 hours
  },
});

// ── Keycloak ────────────────────────────────────────────────────
const keycloakConfig = {
  realm: process.env.KEYCLOAK_REALM,
  'auth-server-url': process.env.KEYCLOAK_URL,
  resource: process.env.KEYCLOAK_CLIENT_ID,
  // bearer-only: true means the server validates Authorization: Bearer <jwt>
  // and returns 401 on failure — never redirects to login page.
  // Required for API-only backends called from VS Code (no browser session).
  'bearer-only': true,
  credentials: {
    secret: process.env.KEYCLOAK_CLIENT_SECRET,
  },
  'ssl-required': 'none',
  'confidential-port': 0,
};

// Keycloak needs the store instance (MemoryStore compat API via connect-redis)
export const keycloak = new Keycloak({ store }, keycloakConfig);
