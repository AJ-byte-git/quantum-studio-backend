import express from 'express';
import { redisClient } from '../config/keycloak.js';
import { protect } from '../middleware/auth.js';
import { catchAsync } from '../middleware/errorHandler.js';
import userService from '../services/UserService.js';
import { createAuthStore } from '../services/authStore.js';
import { createAuthFlowRouter } from './authFlow.js';
const router = express.Router();

// login, callback, exchange, refresh and POST logout (V2-AUTH): see authFlow.js.
router.use(createAuthFlowRouter({ store: createAuthStore(redisClient) }));

/**
 * GET /api/auth/logout — browser front-channel logout, kept for compatibility.
 * The extension no longer uses it (it calls POST /logout, see authFlow.js).
 * Note: keycloak-connect's own logout middleware (src/index.js) answers this
 * path first for GET, so this handler only runs if that middleware is moved.
 */
router.get('/logout', (req, res) => {
  const logoutUrl = `${process.env.KEYCLOAK_URL}/realms/${process.env.KEYCLOAK_REALM}/protocol/openid-connect/logout`;
  const redirectUri = encodeURIComponent(`http://localhost:${process.env.PORT || 3000}/api/auth/logged-out`);

  req.session.destroy(() => {
    res.redirect(`${logoutUrl}?post_logout_redirect_uri=${redirectUri}&client_id=${process.env.KEYCLOAK_CLIENT_ID}`);
  });
});

/**
 * GET /api/auth/logged-out
 */
router.get('/logged-out', (req, res) => {
  res.send(`
    <!DOCTYPE html>
    <html>
    <head>
      <title>Quantum Studio – Signed Out</title>
      <style>
        body { font-family: system-ui, sans-serif; display: flex; flex-direction: column;
               align-items: center; justify-content: center; height: 100vh; margin: 0;
               background: #1e1e2e; color: #cdd6f4; }
        h1 { font-size: 2rem; } p { opacity: 0.6; }
      </style>
    </head>
    <body>
      <h1>👋 Signed out</h1>
      <p>You can close this tab and return to VS Code.</p>
      <script>setTimeout(() => window.close(), 3000);</script>
    </body>
    </html>
  `);
});

/**
 * GET /api/auth/me
 * Returns the currently authenticated user's profile.
 */
router.get('/me', protect, catchAsync(async (req, res) => {
  const grant = req.kauth?.grant;
  if (!grant?.access_token?.content) {
    return res.status(401).json({ error: 'Not authenticated.' });
  }

  // Centralized user upsert on each "me" call to keep profile fresh
  const user = await userService.upsertUser(grant.access_token.content);

  return res.json({
    sub: user.keycloak_id,
    email: user.email,
    name: user.display_name,
    preferredUsername: grant.access_token.content.preferred_username,
    roles: grant.access_token.content.realm_access?.roles || [],
  });
}));

/**
 * GET /api/auth/token
 * Returns the raw Keycloak access token string.
 */
router.get('/token', protect, (req, res) => {
  const grant = req.kauth?.grant;
  if (!grant?.access_token?.token) {
    return res.status(401).json({ error: 'No active grant.' });
  }
  return res.json({ access_token: grant.access_token.token });
});

export default router;
