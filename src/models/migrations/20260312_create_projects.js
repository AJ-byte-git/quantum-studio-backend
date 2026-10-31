/**
 * Migration: create_projects
 * Tracks VS Code projects opened by users.
 */

export async function up(knex) {
  const exists = await knex.schema.hasTable('projects');
  if (!exists) {
    await knex.schema.createTable('projects', (table) => {
      table.increments('id').primary();
      table.string('user_id').notNullable().index();
      table.string('name').notNullable();
      table.text('description').nullable();
      table.jsonb('metadata').nullable();
      table.boolean('is_deleted').notNullable().defaultTo(false);
      table.timestamp('created_at').defaultTo(knex.fn.now());
      table.timestamp('updated_at').defaultTo(knex.fn.now());
    });
  }
}

export async function down(knex) {
  await knex.schema.dropTableIfExists('projects');
}
