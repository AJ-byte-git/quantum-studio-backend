import db from '../config/db.js';

/**
 * UserService
 * Centralizes all database operations for users.
 */
class UserService {
  /**
   * Upserts a user based on Keycloak identity data.
   * @param {Object} kauthData - Data from req.kauth.grant.access_token.content
   */
  async upsertUser(kauthData) {
    if (!kauthData?.sub) return null;

    const { sub, email, name, preferred_username } = kauthData;

    // users.display_name is NOT NULL, so always fall back to something.
    const displayName = name || preferred_username || email || 'User';

    const [user] = await db('users')
      .insert({
        keycloak_id: sub,
        email: email || preferred_username || '',
        display_name: displayName,
        is_deleted: false,
      })
      .onConflict('keycloak_id')
      .merge({
        email: email || preferred_username || '',
        display_name: displayName,
        updated_at: db.fn.now(),
      })
      .returning('*');

    return user;
  }

  /**
   * Fetch a single user by their Keycloak ID.
   */
  async getUserBySub(sub) {
    return db('users')
      .where({ keycloak_id: sub, is_deleted: false })
      .first();
  }
}

export default new UserService();
