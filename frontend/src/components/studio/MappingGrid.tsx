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
import type { InputSchema, Mapping } from '../../lib/types';

function CheckChip({ schemaId, expression }: { schemaId: number; expression: string }) {
  const { result, checking } = useSyntaxCheck(schemaId, expression);

  if (checking) return <span className="chip chip-dim">checking…</span>;

  // Nothing typed yet: fall back to what the server last stored, so a reloaded page
  // still shows which rows compile.
  if (!expression.trim()) {
    return <span className="chip chip-dim">unmapped</span>;
  }

  if (!result) return <span className="chip chip-dim">—</span>;
  if (!result.ok) return <span className="chip chip-bad" title={result.error ?? ''}>✗ {result.error}</span>;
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
        <ConfidenceBadge confidence={mapping.confidence} />
        <span>{mapping.master_field_name}</span>
        {mapping.required && <span className="required-marker" title="Required field">*</span>}
        {mapping.source === 'user' && <em className="grid-author" title="edited by a human">✎</em>}
      </td>
      <td>
        <input
          className="grid-expr"
          value={value}
          spellCheck={false}
          disabled={disabled || saving}
          placeholder="DuckDB expression over the source columns"
          onChange={(e) => setValue(e.target.value)}
          onBlur={() => void commit()}
          onKeyDown={(e) => e.key === 'Enter' && e.currentTarget.blur()}
        />
      </td>
      <td className="grid-check">
        <CheckChip schemaId={schema.id} expression={value} />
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
