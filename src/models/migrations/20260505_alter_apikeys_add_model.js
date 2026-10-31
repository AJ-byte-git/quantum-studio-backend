/**
 * Migration: add model column to api_keys
 * Stores the AI model name (e.g. "gemini-2.0-flash") per stored key.
 * Nullable — backend falls back to a default constant when null.
 */

export async function up(knex) {
  const hasCol = await knex.schema.hasColumn('api_keys', 'model');
  if (!hasCol) {
    await knex.schema.alterTable('api_keys', (table) => {
      table.string('model', 100).nullable();
    });
  }
}

export async function down(knex) {
  await knex.schema.alterTable('api_keys', (table) => {
    table.dropColumn('model');
  });
}
