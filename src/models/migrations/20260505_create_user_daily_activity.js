/**
 * Migration: create_user_daily_activity
 * Tracks daily exercise completion per user for streak counting
 * and progress dashboards.
 */

export async function up(knex) {
  const exists = await knex.schema.hasTable('user_daily_activity');
  if (!exists) {
    await knex.schema.createTable('user_daily_activity', (table) => {
      // keycloak sub — matches users.keycloak_id
      table.string('user_id').notNullable();
      table.date('activity_date').notNullable();
      table.integer('exercises_completed').notNullable().defaultTo(0);
      // Composite PK: one row per user per day
      table.primary(['user_id', 'activity_date']);
    });
  }
}

export async function down(knex) {
  await knex.schema.dropTableIfExists('user_daily_activity');
}
