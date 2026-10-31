/**
 * Migration: add usage_count column to api_keys
 */

export async function up(knex) {
  const hasCol = await knex.schema.hasColumn('api_keys', 'usage_count');
  if (!hasCol) {
    await knex.schema.alterTable('api_keys', (table) => {
      table.integer('usage_count').defaultTo(0).notNullable();
    });
  }
}

export async function down(knex) {
  await knex.schema.alterTable('api_keys', (table) => {
    table.dropColumn('usage_count');
  });
}
