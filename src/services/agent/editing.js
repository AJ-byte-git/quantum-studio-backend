/**
 * Search/replace edits on the agent's working copy (V2-F7 `propose_edit`).
 *
 * Every block's `search` must occur exactly once in the text as it stands when that block is applied (blocks
 * apply in order). If any block fails, nothing changes: the caller keeps the old working copy and tells the
 * model why, so it can retry with more context.
 */

export const MAX_EDIT_BLOCKS = 20;
export const MAX_BLOCK_CHARS = 20_000;

function countOccurrences(text, needle) {
  let n = 0;
  for (let i = text.indexOf(needle); i !== -1; i = text.indexOf(needle, i + 1)) n++;
  return n;
}

/**
 * `{ ok: true, text }` or `{ ok: false, error, block }` (block = 0-based index of the failing block).
 * `edits` is `[{ search, replace }]`; `search` must be non-empty.
 */
export function applyEdits(text, edits) {
  if (!Array.isArray(edits) || edits.length === 0) return { ok: false, error: '`edits` must be a non-empty list of { search, replace } blocks.', block: null };
  if (edits.length > MAX_EDIT_BLOCKS) return { ok: false, error: `At most ${MAX_EDIT_BLOCKS} blocks per edit.`, block: null };
  let out = text;
  for (let i = 0; i < edits.length; i++) {
    const search = typeof edits[i]?.search === 'string' ? edits[i].search.replace(/\r\n/g, '\n') : null;
    const replace = typeof edits[i]?.replace === 'string' ? edits[i].replace.replace(/\r\n/g, '\n') : null;
    if (!search || replace === null) return { ok: false, error: `Block ${i + 1}: \`search\` (non-empty) and \`replace\` must be strings.`, block: i };
    if (search.length > MAX_BLOCK_CHARS || replace.length > MAX_BLOCK_CHARS) {
      return { ok: false, error: `Block ${i + 1} is too long (over ${MAX_BLOCK_CHARS} characters).`, block: i };
    }
    const n = countOccurrences(out, search);
    if (n === 0) {
      return { ok: false, error: `Block ${i + 1}: the search text was not found. It must match the file exactly, including indentation and whitespace. Call read_active_file to see the current text.`, block: i };
    }
    if (n > 1) {
      return { ok: false, error: `Block ${i + 1}: the search text occurs ${n} times. Include more surrounding lines so it matches exactly once.`, block: i };
    }
    const at = out.indexOf(search);
    out = out.slice(0, at) + replace + out.slice(at + search.length);
  }
  return { ok: true, text: out };
}

/**
 * The 1-based line range in `after` that differs from `before` (common prefix and suffix lines removed), or null
 * when the texts are equal. A pure deletion gives the line where text was removed.
 */
export function changedLines(before, after) {
  if (before === after) return null;
  const a = before.split('\n');
  const b = after.split('\n');
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length - 1;
  let endB = b.length - 1;
  while (endA >= start && endB >= start && a[endA] === b[endB]) { endA--; endB--; }
  const first = start + 1;
  const last = Math.max(first, endB + 1);
  return { first, last };
}

/** "Edited line 4" / "Edited lines 4–9". */
export function describeLines(range) {
  if (!range) return 'No change';
  return range.first === range.last ? `Edited line ${range.first}` : `Edited lines ${range.first}–${range.last}`;
}
