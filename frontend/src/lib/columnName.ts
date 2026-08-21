// A column name is an SQL identifier, not a label. A master field's name becomes the
// `AS <alias>` in the generated MAP select and the header of the exported parquet
// (§3.7); an input field's name is the vocabulary mapping expressions are written
// against (§3.9). The API enforces that rule — and enforced it *only* there, so a
// person could fill in a whole master schema in friendly prose and learn at Save that
// all five names were rejected.
//
// These helpers move the rule to where the typing happens. The server stays the
// authority; this is the part that keeps the form from producing a request it knows
// will be refused.
//
// `toColumnName` mirrors the server's `_safe_column_name`, which already slugs vendor
// header rows at draft time — so a source column called "Full Name" in the file and a
// master field typed as "Full Name" here land on the same `full_name`.

/** Letters, digits and underscore, at least one letter or digit, never leading with a
 *  digit — the same predicate the API's `name` validators apply. */
export function isLegalColumnName(name: string): boolean {
  const value = name.trim();
  return (
    /^[_\p{L}\p{N}]+$/u.test(value) &&
    /[\p{L}\p{N}]/u.test(value) &&
    !/^\p{Nd}/u.test(value)
  );
}

/** `"Paid Amount"` → `"paid_amount"`. A name that is already legal comes back
 *  untouched — capitals are legal, and rewriting a working name is not this function's
 *  business. A name no slugging can rescue (empty, or leading with a digit) also comes
 *  back untouched, because every repair is a guess at what the person meant: better
 *  visibly wrong, with the hint beside it, than silently invented. */
export function toColumnName(raw: string): string {
  const value = raw.trim();
  if (isLegalColumnName(value)) return value;
  const slug = value
    .toLowerCase()
    .replace(/[^\p{L}\p{N}_]+/gu, '_')
    .replace(/^_+|_+$/g, '');
  return isLegalColumnName(slug) ? slug : value;
}

export const COLUMN_NAME_HINT =
  'Column names are SQL identifiers: letters, digits and underscore, not leading with a digit.';

/** DuckDB types offered in both studios' type pickers.
 *
 *  One list, because a master field's declared type and a source column's guessed type
 *  are drawn from the same vocabulary — they were two near-identical arrays that had
 *  already diverged by a `JSON`. Neither list is a closed set: the server takes any
 *  DuckDB type name verbatim (§3.7), so `withCurrent` keeps a value the list has never
 *  heard of selectable instead of silently swapping it for the first option. */
export const COLUMN_TYPES = [
  'VARCHAR',
  'INTEGER',
  'BIGINT',
  'DECIMAL(18,2)',
  'DOUBLE',
  'BOOLEAN',
  'DATE',
  'TIMESTAMP',
  'JSON',
] as const;

/** The type list with `current` guaranteed present, so a hand-written type survives
 *  a render. Both studios did this, one with a spread and one with a Set. */
export function withCurrent(current: string): string[] {
  return COLUMN_TYPES.includes(current as (typeof COLUMN_TYPES)[number])
    ? [...COLUMN_TYPES]
    : [current, ...COLUMN_TYPES];
}

/** Normalise a list of named things, and say which names no slugging can rescue.
 *
 *  Both studios ran this before saving — blur normalises as you go, but Save can be
 *  reached without ever leaving the last input, and a name that is empty or leads with
 *  a digit never normalises at all. Catching it here beats a round trip that comes back
 *  as one toast listing every rejected field after the whole form is filled in.
 *
 *  Returns the normalised list whether or not it is clean: the caller writes it back so
 *  the person sees what was fixed alongside what still needs fixing. */
export function normalizeNames<T extends { name: string }>(
  fields: T[],
): { named: T[]; illegal: T[] } {
  const named = fields.map((field) => ({ ...field, name: toColumnName(field.name) }));
  return { named, illegal: named.filter((field) => !isLegalColumnName(field.name)) };
}

/** "Rename 2 columns before saving", with the offenders listed and the rule restated.
 *  `noun` is the only thing the two studios worded differently — fields vs columns. */
export function renameFirstToast(noun: string, illegal: { name: string }[]) {
  const count = illegal.length === 1 ? `one ${noun}` : `${illegal.length} ${noun}s`;
  return {
    tone: 'error' as const,
    title: `Rename ${count} before saving`,
    lines: [
      illegal.map((field) => field.name.trim() || '(unnamed)').join(', '),
      COLUMN_NAME_HINT,
    ],
    sticky: true,
  };
}
