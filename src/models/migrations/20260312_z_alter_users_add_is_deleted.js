/**
 * Migration: add_is_deleted_to_users
 * Adds the is_deleted soft-delete column to the existing users table.
 */

export async function up(knex) {
  const hasColumn = await knex.schema.hasColumn('users', 'is_deleted');
  if (!hasColumn) {
    await knex.schema.alterTable('users', (table) => {
      table.boolean('is_deleted').notNullable().defaultTo(false);
    });
  }
}

export async function down(knex) {
  await knex.schema.alterTable('users', (table) => {
    table.dropColumn('is_deleted');
  });
}
