/**
 * Migration: create_progress_tables
 * Creates progress_learn and progress_exercise tables to track
 * lesson and exercise completion per user per domain.
 */

export async function up(knex) {
  // Track completed lessons from the learning roadmap
  const learnExists = await knex.schema.hasTable('progress_learn');
  if (!learnExists) {
    await knex.schema.createTable('progress_learn', (table) => {
      table.uuid('id').primary().defaultTo(knex.raw('gen_random_uuid()'));
      // keycloak sub — matches users.keycloak_id
      table.string('user_id').notNullable().index();
      table.string('lesson_id', 120).notNullable();
      table.string('domain_id', 80).notNullable();
      table.timestamp('completed_at').notNullable().defaultTo(knex.fn.now());
      table.timestamp('created_at').notNullable().defaultTo(knex.fn.now());
      table.unique(['user_id', 'lesson_id', 'domain_id']);
    });
  }

  // Track completed exercises / practice challenges
  const exerciseExists = await knex.schema.hasTable('progress_exercise');
  if (!exerciseExists) {
    await knex.schema.createTable('progress_exercise', (table) => {
      table.uuid('id').primary().defaultTo(knex.raw('gen_random_uuid()'));
      // keycloak sub — matches users.keycloak_id
      table.string('user_id').notNullable().index();
      table.string('exercise_id', 120).notNullable();
      table.string('domain_id', 80).notNullable();
      table.boolean('passed').notNullable().defaultTo(false);
      table.integer('total_attempts').notNullable().defaultTo(1);
      table.timestamp('first_attempted_at').notNullable().defaultTo(knex.fn.now());
      table.timestamp('completed_at').nullable(); // set when passed = true
      table.timestamp('updated_at').notNullable().defaultTo(knex.fn.now());
      table.unique(['user_id', 'exercise_id', 'domain_id']);
    });
  }
}

export async function down(knex) {
  await knex.schema.dropTableIfExists('progress_exercise');
  await knex.schema.dropTableIfExists('progress_learn');
}
