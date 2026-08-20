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
