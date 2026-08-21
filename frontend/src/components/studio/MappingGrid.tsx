// Section 4, the centerpiece: one row per master field —
// expression input, syntax/preview chip, regenerate, per-field instruction box (§2.2).
//
// Regenerate and the instruction box need the draft agent (slice 4); everything else
// is live. The grid is a 1:1 render of `mappings` (§3.10), so a row exists for every
// master field whether or not anyone has mapped it — an unmapped required field has to
// be visible to be fixable.
//
// Saving is on blur, not on keystroke: every save re-checks the expression server-side
// and rewrites the row, and doing that per character would make the gate flicker.

import { useState } from 'react';
import { ConfidenceBadge } from '../common/ConfidenceBadge';
import { useSyntaxCheck } from '../../lib/useSyntaxCheck';
import type { CheckResult, InputSchema, Mapping } from '../../lib/types';

/** The state of one row at a glance. The failure *message* is not here — it goes under
 *  the input, where the column is wide enough to hold it — so this stays one short line
 *  per row and the column reads as a status column. */
function CheckChip({
  result,
  checking,
  expression,
}: {
  result: CheckResult | null;
  checking: boolean;
  expression: string;
}) {
  if (checking) return <span className="chip chip-dim">checking…</span>;

  // Nothing typed yet: fall back to what the server last stored, so a reloaded page
  // still shows which rows compile.
  if (!expression.trim()) {
    return <span className="chip chip-dim">unmapped</span>;
  }

  if (!result) return <span className="chip chip-dim">—</span>;
  if (!result.ok) return <span className="chip chip-bad">✗ error</span>;
  // The answer worth having: not "this parses" but "this produces 1985-03-14".
  return (
    <span className="chip chip-ok">
      ✓{result.preview !== null && <em> → {result.preview}</em>}
    </span>
  );
}

function Row({
  schema,
  mapping,
  onSave,
  disabled,
}: {
  schema: InputSchema;
  mapping: Mapping;
  onSave: (masterFieldId: number, body: { expression_sql?: string | null }) => Promise<void>;
  disabled: boolean;
}) {
  const [value, setValue] = useState(mapping.expression_sql ?? '');
  const [saving, setSaving] = useState(false);
  // Checked here rather than inside the chip, because two cells now render the verdict:
  // the chip says which row is broken, the line under the input says why.
  const { result, checking } = useSyntaxCheck(schema.id, value);
  const failure = !checking && value.trim() !== '' && result && !result.ok ? result.error : null;

  const commit = async () => {
    if (value === (mapping.expression_sql ?? '')) return;
    setSaving(true);
    try {
      await onSave(mapping.master_field_id, { expression_sql: value || null });
    } finally {
      setSaving(false);
    }
  };

  return (
    <tr>
      <td className="grid-field">
        {/* The flex row lives on this span, not on the cell: a `td` with
            `display: flex` stops being a table cell, so it no longer shares the row's
            height with the expression input beside it and its label drifts upwards. */}
        <span className="grid-field-inner">
          <ConfidenceBadge confidence={mapping.confidence} />
          <span>{mapping.master_field_name}</span>
          {mapping.required && <span className="required-marker" title="Required field">*</span>}
          {mapping.source === 'user' && <em className="grid-author" title="edited by a human">✎</em>}
        </span>
      </td>
      <td>
        <input
          className={`grid-expr${failure ? ' is-invalid' : ''}`}
          value={value}
          spellCheck={false}
          disabled={disabled || saving}
          placeholder="DuckDB expression over the source columns"
          onChange={(e) => setValue(e.target.value)}
          onBlur={() => void commit()}
          onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
        />
        {failure && <p className="expr-error">{failure}</p>}
      </td>
      <td className="grid-check">
        <CheckChip result={result} checking={checking} expression={value} />
      </td>
    </tr>
  );
}

export function MappingGrid({
  schema,
  onSave,
  editable,
}: {
  schema: InputSchema;
  onSave: (masterFieldId: number, body: { expression_sql?: string | null }) => Promise<void>;
  /** Read-only until the page is explicitly in edit mode. Archived schemas remain
   *  historical records; editing a committed one returns it to draft on first save. */
  editable: boolean;
}) {
  const frozen = !editable || schema.status === 'archived';

  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Mappings</h2>
        <span className="panel-note">
          {schema.status === 'archived'
            ? 'archived'
            : frozen
              ? 'read-only — use ✎ edit to change it'
              : 'one expression per target field'}
        </span>
      </div>
      <table className="grid">
        <thead>
          <tr>
            <th>Target field</th>
            <th>Expression</th>
            <th>Check</th>
          </tr>
        </thead>
        <tbody>
          {schema.mappings.map((mapping) => (
            <Row
              key={mapping.master_field_id}
              schema={schema}
              mapping={mapping}
              onSave={onSave}
              disabled={frozen}
            />
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default MappingGrid;
