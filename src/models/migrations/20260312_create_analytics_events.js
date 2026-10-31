/**
 * Migration: create_analytics_events
 * Stores telemetry events from the VS Code extension.
 * user_id is nullable to allow anonymous events.
 */

export async function up(knex) {
  const exists = await knex.schema.hasTable('analytics_events');
  if (!exists) {
    await knex.schema.createTable('analytics_events', (table) => {
      table.increments('id').primary();
      table.string('user_id').nullable().index();   // Keycloak sub, or null for anonymous
      table.string('event_type').notNullable();     // e.g. 'file_opened', 'exercise_started'
      table.jsonb('payload').nullable();            // flexible event metadata
      table.timestamp('created_at').defaultTo(knex.fn.now());
    });
  }
}

export async function down(knex) {
  await knex.schema.dropTableIfExists('analytics_events');
}
