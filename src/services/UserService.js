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

    const [user] = await db('users')
      .insert({
        keycloak_id: sub,
        email: email || preferred_username || '',
        display_name: name || preferred_username || null,
        is_deleted: false,
      })
      .onConflict('keycloak_id')
      .merge({
        email: email || preferred_username || '',
        display_name: name || preferred_username || null,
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
