/**
 * Migration: add provider column to api_keys
 * Adds AI model name (e.g. "OpenAI", "Anthropic") to api_keys table.
 */

export async function up(knex) {
  const hasCol = await knex.schema.hasColumn('api_keys', 'provider');
  if (!hasCol) {
    await knex.schema.alterTable('api_keys', (table) => {
      table.string('provider', 80).notNullable().defaultTo('unknown');
    });
  }
}

export async function down(knex) {
  await knex.schema.alterTable('api_keys', (table) => {
    table.dropColumn('provider');
  });
}
