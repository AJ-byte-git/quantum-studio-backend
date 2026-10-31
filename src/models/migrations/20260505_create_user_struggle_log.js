/**
 * Migration: create_user_struggle_log
 * Tracks per-concept failure rates to support the adaptive learning path.
 * On each practice attempt: upsert this table.
 * - Failed attempt: increment attempts + failures
 * - Passed attempt: increment attempts only
 * Struggle score = failures / attempts (computed at query time).
 */

export async function up(knex) {
  const exists = await knex.schema.hasTable('user_struggle_log');
  if (!exists) {
    await knex.schema.createTable('user_struggle_log', (table) => {
      table.uuid('id').primary().defaultTo(knex.raw('gen_random_uuid()'));
      // keycloak sub — matches users.keycloak_id
      table.string('user_id').notNullable().index();
      // e.g. 'hadamard-gate', 'bell-state', 'entanglement'
      table.string('concept_id', 100).notNullable();
      table.integer('attempts').notNullable().defaultTo(0);
      table.integer('failures').notNullable().defaultTo(0);
      table.timestamp('last_attempted_at').notNullable().defaultTo(knex.fn.now());
      // One row per user per concept
      table.unique(['user_id', 'concept_id']);
    });
  }
}

export async function down(knex) {
  await knex.schema.dropTableIfExists('user_struggle_log');
}
