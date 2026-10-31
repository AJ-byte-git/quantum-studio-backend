/**
 * Migration: drop_announcements
 * The announcements table is being removed from the project scope.
 */

export async function up(knex) {
  await knex.schema.dropTableIfExists('announcements');
}

export async function down(knex) {
  // Recreate the table if rolling back
  const exists = await knex.schema.hasTable('announcements');
  if (!exists) {
    await knex.schema.createTable('announcements', (table) => {
      table.increments('id').primary();
      table.string('title').notNullable();
      table.text('body').notNullable();
      table.string('type').notNullable().defaultTo('info');
      table.boolean('is_active').notNullable().defaultTo(true);
      table.timestamp('published_at').defaultTo(knex.fn.now());
      table.timestamp('expires_at').nullable();
      table.timestamp('created_at').defaultTo(knex.fn.now());
      table.timestamp('updated_at').defaultTo(knex.fn.now());
    });
  }
}
