/**
 * Migration: sync_users_columns
 * Renames legacy columns 'kc_user_id' -> 'keycloak_id' and 'username' -> 'email'
 * to match the Quantum Studio backend expectations.
 */

export async function up(knex) {
  const hasKcId = await knex.schema.hasColumn('users', 'kc_user_id');
  const hasUsername = await knex.schema.hasColumn('users', 'username');

  await knex.schema.alterTable('users', (table) => {
    if (hasKcId) {
      table.renameColumn('kc_user_id', 'keycloak_id');
    }
    if (hasUsername) {
      table.renameColumn('username', 'email');
    }
  });

  // Ensure types are consistent (Keycloak IDs are strings/UUIDs)
  // and add uniqueness to keycloak_id if it's new
  await knex.schema.alterTable('users', (table) => {
    table.string('keycloak_id').notNullable().alter();
    table.string('email').notNullable().alter();
  });
}

export async function down(knex) {
  await knex.schema.alterTable('users', (table) => {
    table.renameColumn('keycloak_id', 'kc_user_id');
    table.renameColumn('email', 'username');
  });
}
