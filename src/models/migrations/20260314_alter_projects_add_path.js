/**
 * Migration: add path column to projects
 * Allows the extension to store the workspace folder path for deduplication.
 */

export async function up(knex) {
  const hasCol = await knex.schema.hasColumn('projects', 'path');
  if (!hasCol) {
    await knex.schema.alterTable('projects', (table) => {
      table.text('path').nullable();
    });
  }
}

export async function down(knex) {
  await knex.schema.alterTable('projects', (table) => {
    table.dropColumn('path');
  });
}
