/**
 * Migration: create_api_keys
 */

export async function up(knex) {
  const exists = await knex.schema.hasTable('api_keys');
  if (!exists) {
    await knex.schema.createTable('api_keys', (table) => {
      table.increments('id').primary();
      table.string('user_id').notNullable().index();
      table.string('label').notNullable();
      table.string('provider').notNullable();
      table.text('secret_key').notNullable();
      table.string('key_hint').notNullable();
      table.boolean('is_deleted').notNullable().defaultTo(false);
      table.timestamp('created_at').defaultTo(knex.fn.now());
      table.timestamp('updated_at').defaultTo(knex.fn.now());
    });
  }
}

export async function down(knex) {
  await knex.schema.dropTableIfExists('api_keys');
}
