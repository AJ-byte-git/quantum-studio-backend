/**
 * Migration: alter_practice_attempts_add_context_snapshot
 * Adds the context_snapshot column to store the user's circuit code
 * at the time of each attempt. Used for circuit diagram rendering
 * and adaptive analysis.
 */

export async function up(knex) {
  const hasColumn = await knex.schema.hasColumn('practice_attempts', 'context_snapshot');
  if (!hasColumn) {
    await knex.schema.alterTable('practice_attempts', (table) => {
      // TEXT — stores raw Python/Qiskit code, can be large
      table.text('context_snapshot').nullable();
    });
  }
}

export async function down(knex) {
  const hasColumn = await knex.schema.hasColumn('practice_attempts', 'context_snapshot');
  if (hasColumn) {
    await knex.schema.alterTable('practice_attempts', (table) => {
      table.dropColumn('context_snapshot');
    });
  }
}
