import express from 'express';
import { keycloak } from '../config/keycloak.js';
import { protect, getUser } from '../middleware/auth.js';
import { catchAsync } from '../middleware/errorHandler.js';
import userService from '../services/UserService.js';
const router = express.Router();

/**
 * GET /api/auth/login
 * Redirects the browser to the Keycloak login page.
 * After login, Keycloak sends the user back to /api/auth/callback
 * which exchanges the code for a token and forwards it to VS Code.
 */
router.get('/login', (req, res) => {
  const redirectParam = req.query.redirect;
  if (!redirectParam) {
    return res.status(400).send('Missing `redirect` query parameter.');
  }

  const backendBase = `http://localhost:${process.env.PORT || 3000}`;
  const callbackUrl = encodeURIComponent(`${backendBase}/api/auth/callback`);
  const vscodeRedirect = encodeURIComponent(String(redirectParam));

  const authUrl =
    `${process.env.KEYCLOAK_URL}/realms/${process.env.KEYCLOAK_REALM}` +
    `/protocol/openid-connect/auth` +
    `?client_id=${encodeURIComponent(process.env.KEYCLOAK_CLIENT_ID)}` +
    `&redirect_uri=${callbackUrl}` +
    `&response_type=code` +
    `&scope=openid+profile+email` +
    `&state=${vscodeRedirect}`;

  res.redirect(authUrl);
});

/**
 * GET /api/auth/callback
 * Keycloak redirects here with ?code=...&state=<vscode-callback-url>
 * We exchange the code for tokens and forward the access_token to VS Code.
 */
router.get('/callback', catchAsync(async (req, res) => {
  const { code, state } = req.query;
  if (!code || !state) {
    return res.status(400).send('Missing code or state.');
  }

  const backendBase = `http://localhost:${process.env.PORT || 3000}`;
  const callbackUrl = `${backendBase}/api/auth/callback`;
  const tokenEndpoint =
    `${process.env.KEYCLOAK_URL}/realms/${process.env.KEYCLOAK_REALM}/protocol/openid-connect/token`;

  // Exchange auth code for tokens via POST to Keycloak
  const params = new URLSearchParams({
    grant_type: 'authorization_code',
    client_id: process.env.KEYCLOAK_CLIENT_ID,
    client_secret: process.env.KEYCLOAK_CLIENT_SECRET || '',
    redirect_uri: callbackUrl,
    code: String(code),
  });

  const tokenRes = await fetch(tokenEndpoint, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: params.toString(),
  });

  if (!tokenRes.ok) {
    const err = await tokenRes.text();
    console.error('[auth/callback] Token exchange failed:', err);
    return res.status(500).send('Token exchange failed.');
  }

  const tokens = await tokenRes.json();
  const accessToken = tokens.access_token;

  // Forward the token to the VS Code local callback server
  const vscodeCallbackUrl = new URL(decodeURIComponent(String(state)));
  vscodeCallbackUrl.searchParams.set('token', accessToken);

  // Show success page + auto-redirect VS Code
  res.send(`<!DOCTYPE html>
    <html>
    <head>
      <title>Quantum Studio – Signed In</title>
      <style>
        body { font-family: system-ui, sans-serif; display: flex; flex-direction: column;
               align-items: center; justify-content: center; height: 100vh; margin: 0;
               background: #1e1e2e; color: #cdd6f4; }
        h1 { font-size: 2rem; } p { opacity: 0.6; }
      </style>
    </head>
    <body>
      <h1>✅ Signed in!</h1>
      <p>Returning to VS Code…</p>
      <script>
        window.location.href = ${JSON.stringify(vscodeCallbackUrl.toString())};
        setTimeout(() => window.close(), 3000);
      </script>
    </body>
    </html>`);
}));

/**
 * GET /api/auth/logout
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
