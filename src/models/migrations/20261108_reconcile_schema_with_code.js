/**
 * Migration: reconcile_schema_with_code
 *
 * The route code and the earlier migrations disagreed on a few column names.
 * This migration brings any database built from those migrations in line with
 * what the code reads and writes. It is idempotent: every step checks the
 * current state first and does nothing if the step has already been applied.
 *
 *   api_keys         + key_hash (text, nullable)        encrypted API key (apiKeys.js, ai.js)
 *                    + revoked  (boolean NOT NULL false)
 *                    secret_key, key_hint -> nullable   the code never writes them
 *   projects         user_id  -> owner_id               (projects.js)
 *   analytics_events payload  -> event_metadata         (analytics.js)
 *
 * Non-destructive: nothing is dropped from a table that holds data. Renames
 * keep every row. New NOT NULL columns have defaults, so existing rows are fine.
 * Row counts for the affected tables are logged before any change.
 *
 * `announcements` is intentionally NOT recreated: its route file is not mounted
 * (see src/index.js) and the table was dropped on purpose by
 * 20260505_drop_announcements.js.
 *
 * ID types are left as they are. api_keys.user_id, projects.owner_id and
 * analytics_events.user_id are varchar(255) columns that hold the stringified
 * users.id; the other user tables hold the Keycloak `sub`.
 */

const AFFECTED_TABLES = ['api_keys', 'projects', 'analytics_events'];

async function isNotNull(knex, table, column) {
  const res = await knex.raw(
    `SELECT is_nullable FROM information_schema.columns
      WHERE table_schema = current_schema() AND table_name = ? AND column_name = ?`,
    [table, column]
  );
  return res.rows.length > 0 && res.rows[0].is_nullable === 'NO';
}

async function indexExists(knex, name) {
  const res = await knex.raw(
    `SELECT 1 FROM pg_indexes WHERE schemaname = current_schema() AND indexname = ?`,
    [name]
  );
  return res.rows.length > 0;
}

async function rowCount(knex, table) {
  const [{ count }] = await knex(table).count('* as count');
  return Number(count);
}

async function logRowCounts(knex, label) {
  for (const table of AFFECTED_TABLES) {
    if (await knex.schema.hasTable(table)) {
      console.log(`[reconcile] ${label}: ${table} has ${await rowCount(knex, table)} row(s)`);
    }
  }
}

/** Rename `from` -> `to` only when `from` exists and `to` does not. */
async function renameColumnIfNeeded(knex, table, from, to) {
  if (!(await knex.schema.hasTable(table))) return false;
  const hasFrom = await knex.schema.hasColumn(table, from);
  const hasTo = await knex.schema.hasColumn(table, to);
  if (!hasFrom || hasTo) return false;
  await knex.schema.alterTable(table, (t) => t.renameColumn(from, to));
  console.log(`[reconcile] ${table}: renamed ${from} -> ${to}`);
  return true;
}

async function renameIndexIfNeeded(knex, from, to) {
  if ((await indexExists(knex, from)) && !(await indexExists(knex, to))) {
    await knex.raw('ALTER INDEX ?? RENAME TO ??', [from, to]);
  }
}

export async function up(knex) {
  await logRowCounts(knex, 'before');

  // ── api_keys ───────────────────────────────────────────────────────────────
  if (await knex.schema.hasTable('api_keys')) {
    if (!(await knex.schema.hasColumn('api_keys', 'key_hash'))) {
      await knex.schema.alterTable('api_keys', (t) => t.text('key_hash').nullable());
      console.log('[reconcile] api_keys: added key_hash');
    }
    if (!(await knex.schema.hasColumn('api_keys', 'revoked'))) {
      await knex.schema.alterTable('api_keys', (t) =>
        t.boolean('revoked').notNullable().defaultTo(false)
      );
      console.log('[reconcile] api_keys: added revoked');
    }
    // Legacy columns the code never writes: keep them (and their data) but stop requiring them.
    for (const col of ['secret_key', 'key_hint']) {
      if (
        (await knex.schema.hasColumn('api_keys', col)) &&
        (await isNotNull(knex, 'api_keys', col))
      ) {
        await knex.raw('ALTER TABLE api_keys ALTER COLUMN ?? DROP NOT NULL', [col]);
        console.log(`[reconcile] api_keys: ${col} is now nullable`);
      }
    }
  }

  // ── projects: user_id -> owner_id ─────────────────────────────────────────
  if (await renameColumnIfNeeded(knex, 'projects', 'user_id', 'owner_id')) {
    await renameIndexIfNeeded(knex, 'projects_user_id_index', 'projects_owner_id_index');
  }

  // ── analytics_events: payload -> event_metadata ───────────────────────────
  await renameColumnIfNeeded(knex, 'analytics_events', 'payload', 'event_metadata');

  await logRowCounts(knex, 'after');
}

/**
 * Reverses what is safely reversible.
 *  - The two renames are reversed (no data is touched).
 *  - api_keys.key_hash and api_keys.revoked are dropped ONLY when no row holds a key_hash
 *    value; otherwise they are kept, because dropping them would destroy stored keys.
 *  - secret_key / key_hint get NOT NULL back ONLY when no row has NULL in them. Rows
 *    written by the current code leave them NULL, so with real data the constraint stays relaxed.
 * Anything skipped is logged.
 */
export async function down(knex) {
  await renameColumnIfNeeded(knex, 'analytics_events', 'event_metadata', 'payload');

  if (await renameColumnIfNeeded(knex, 'projects', 'owner_id', 'user_id')) {
    await renameIndexIfNeeded(knex, 'projects_owner_id_index', 'projects_user_id_index');
  }

  if (await knex.schema.hasTable('api_keys')) {
    for (const col of ['secret_key', 'key_hint']) {
      if (!(await knex.schema.hasColumn('api_keys', col))) continue;
      if (await isNotNull(knex, 'api_keys', col)) continue;
      const [{ count }] = await knex('api_keys').whereNull(col).count('* as count');
      if (Number(count) === 0) {
        await knex.raw('ALTER TABLE api_keys ALTER COLUMN ?? SET NOT NULL', [col]);
      } else {
        console.warn(`[reconcile:down] api_keys.${col} left nullable: ${count} row(s) have NULL`);
      }
    }

    const hasKeyHash = await knex.schema.hasColumn('api_keys', 'key_hash');
    let keepKeyHash = false;
    if (hasKeyHash) {
      const [{ count }] = await knex('api_keys').whereNotNull('key_hash').count('* as count');
      keepKeyHash = Number(count) > 0;
      if (keepKeyHash) {
        console.warn(`[reconcile:down] api_keys.key_hash kept: ${count} row(s) hold encrypted keys`);
      }
    }
    if (hasKeyHash && !keepKeyHash) {
      await knex.schema.alterTable('api_keys', (t) => t.dropColumn('key_hash'));
    }
    if (!keepKeyHash && (await knex.schema.hasColumn('api_keys', 'revoked'))) {
      await knex.schema.alterTable('api_keys', (t) => t.dropColumn('revoked'));
    }
  }
}
