/**
 * Migration: create_practice_attempts
 * Tracks exercise attempt history per user.
 */

export async function up(knex) {
  const exists = await knex.schema.hasTable('practice_attempts');
  if (!exists) {
    await knex.schema.createTable('practice_attempts', (table) => {
      table.uuid('id').primary().defaultTo(knex.raw('gen_random_uuid()'));
      table.string('user_id').notNullable().index();
      table.string('exercise_id', 80).notNullable();
      table.string('domain_id', 80).notNullable();
      table.boolean('passed').notNullable().defaultTo(false);
      table.integer('attempt_count').notNullable().defaultTo(1);
      table.timestamp('last_attempted_at').defaultTo(knex.fn.now());
      table.timestamp('created_at').defaultTo(knex.fn.now());
      table.unique(['user_id', 'exercise_id', 'domain_id']);
    });
  }
}

export async function down(knex) {
  await knex.schema.dropTableIfExists('practice_attempts');
}
