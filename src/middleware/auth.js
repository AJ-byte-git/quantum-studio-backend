import { keycloak } from '../config/keycloak.js';

/**
 * Protects a route — returns 401 if the request has no valid Keycloak token/session.
 * Usage: router.get('/protected', protect, handler)
 */
export const protect = keycloak.protect();

/**
 * Optional auth — attaches req.kauth.grant if a valid token is present,
 * but never blocks the request. Useful for routes that behave differently
 * for logged-in vs anonymous users.
 */
export function optionalAuth(req, res, next) {
  keycloak.checkSso()(req, res, next);
}

/**
 * Extracts a clean user object from the Keycloak grant attached to req.
 * Returns null if not authenticated.
 */
export function getUser(req) {
  const grant = req.kauth?.grant;
  if (!grant) return null;

  const token = grant.access_token;
  const content = token?.content;

  return {
    sub: content?.sub,
    email: content?.email,
    name: content?.name || content?.preferred_username,
    preferredUsername: content?.preferred_username,
    roles: content?.realm_access?.roles || [],
  };
}
