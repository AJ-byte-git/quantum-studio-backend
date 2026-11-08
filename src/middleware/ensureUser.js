import userService from '../services/UserService.js';

/**
 * ensureUser middleware
 *
 * Must be placed AFTER keycloak.protect() on any route that writes user-owned data.
 * Upserts the Keycloak user into the local `users` table and attaches the row as
 * `req.localUser`. Routes use `req.localUser.id` (integer) as the owner key for
 * projects, api_keys and analytics_events. There are no database foreign keys on
 * those columns.
 */
export async function ensureUser(req, res, next) {
  try {
    const grant = req.kauth?.grant;
    if (!grant?.access_token?.content) return next();

    // Upsert and attach the internal users row so handlers can use users.id
    // as the owner key (projects.owner_id, api_keys.user_id, etc).
    req.localUser = await userService.upsertUser(grant.access_token.content);

    next();
  } catch (err) {
    console.error('[ensureUser]', err);
    next(); // non-fatal — let the route handle DB errors itself
  }
}
