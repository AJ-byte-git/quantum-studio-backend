/**
 * Migration: alter_practice_attempts_full_history
 *
 * Changes practice_attempts from an upsert model (one row per user+exercise+domain)
 * to a full history model (every attempt is a new row).
 *
 * - Drops the unique constraint on (user_id, exercise_id, domain_id)
 * - Drops attempt_count (no longer needed — count rows instead)
 * - Renames last_attempted_at -> attempted_at (each row is a single point in time)
 */

export async function up(knex) {
  // 1. Drop the unique constraint
  await knex.schema.alterTable('practice_attempts', (table) => {
    table.dropUnique(['user_id', 'exercise_id', 'domain_id']);
  });

  // 2. Drop attempt_count column
  const hasAttemptCount = await knex.schema.hasColumn('practice_attempts', 'attempt_count');
  if (hasAttemptCount) {
    await knex.schema.alterTable('practice_attempts', (table) => {
      table.dropColumn('attempt_count');
    });
  }

  // 3. Rename last_attempted_at -> attempted_at
  const hasLast = await knex.schema.hasColumn('practice_attempts', 'last_attempted_at');
  if (hasLast) {
    await knex.schema.alterTable('practice_attempts', (table) => {
      table.renameColumn('last_attempted_at', 'attempted_at');
    });
  }
}

export async function down(knex) {
  // Restore unique constraint
  await knex.schema.alterTable('practice_attempts', (table) => {
    table.unique(['user_id', 'exercise_id', 'domain_id']);
  });

  // Restore attempt_count
  const hasAttemptCount = await knex.schema.hasColumn('practice_attempts', 'attempt_count');
  if (!hasAttemptCount) {
    await knex.schema.alterTable('practice_attempts', (table) => {
      table.integer('attempt_count').notNullable().defaultTo(1);
    });
  }

  // Restore column name
  const hasAttempted = await knex.schema.hasColumn('practice_attempts', 'attempted_at');
  if (hasAttempted) {
    await knex.schema.alterTable('practice_attempts', (table) => {
      table.renameColumn('attempted_at', 'last_attempted_at');
    });
  }
}
