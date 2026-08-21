// Route: /schema/:id — two-panel review, sticky commit footer (§2.2)
// Also serves master-schema mode via ?type=master
//
// Left: what the file is (the fingerprint's own answers) and the source columns with
// real sample values. Right: the mapping grid. The commit footer is sticky because the
// gate's verdict is the one thing you want visible while scrolling a 40-row grid.
//
// The agent-shaped parts of §2.2 — confidence-driven auto-expand, per-field regenerate,
// the filename-pattern tester — arrive with the draft agent. What is here is everything
// the deterministic slice can honestly show.

import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { AppShell, PageHead } from '../components/common/AppShell';
import { Icon } from '../components/common/Icon';
import { MappingGrid } from '../components/studio/MappingGrid';
import MasterStudio from './MasterStudio';
import { StatusPill } from '../components/common/StatusPill';
import { schemas as api } from '../lib/api';
import { COLUMN_NAME_HINT, isLegalColumnName, toColumnName } from '../lib/columnName';
import { useStore } from '../store';
import type { ApiError, BlockingField, GateResult, InputField, InputFieldInput, InputSchema, MasterSchema } from '../lib/types';

type MetadataDraft = Pick<InputSchema,
  'vendor' | 'master_schema_id' | 'file_format' | 'delimiter' | 'quote_char' | 'has_header' | 'skip_rows' |
  'encoding' | 'row_width' | 'ncols' | 'filename_patterns' | 'precondition_sql'>;

const STEPS = ['File metadata', 'Source columns', 'Mappings'];
const SOURCE_TYPES = ['VARCHAR', 'INTEGER', 'BIGINT', 'DECIMAL(18,2)', 'DOUBLE', 'BOOLEAN', 'DATE', 'TIMESTAMP'];

function metadataDraft(schema: InputSchema): MetadataDraft {
  return {
    vendor: schema.vendor,
    master_schema_id: schema.master_schema_id,
    file_format: schema.file_format,
    delimiter: schema.delimiter,
    quote_char: schema.quote_char,
    has_header: schema.has_header,
    skip_rows: schema.skip_rows,
    encoding: schema.encoding,
    row_width: schema.row_width,
    ncols: schema.ncols,
    filename_patterns: schema.filename_patterns,
    precondition_sql: schema.precondition_sql,
  };
}

function sourceFieldInputs(fields: InputField[]): InputFieldInput[] {
  return fields.map(({ id, name, dtype_guess, width }) => ({ id, name, dtype_guess, width }));
}

/** What the schema is called, as the server would name it.
 *
 *  Read, never rebuilt. This page used to compose the name itself from vendor, master
 *  and column count — and had no copy of the shape token the server appends for a
 *  non-comma feed, so a pipe extract previewed `acme_claims_4_v1` and committed as
 *  `acme_claims_4_pipe_v1`. There is one composer now and it lives on the server; the
 *  cost is that the preview follows a save rather than a keystroke, which is said out
 *  loud rather than papered over with a name that might be wrong. */
function schemaNamePreview(schema: InputSchema, dirty: boolean): string {
  if (schema.projected_system_name === null) return 'Generated after an output master is selected';
  return dirty ? `${schema.projected_system_name} — updates when you save` : schema.projected_system_name;
}

/** The naming rules a schema claims files by (§3.8). A list, not a field, because one
 *  feed outlives one naming convention: when a vendor renames acme_claims_0818.csv to
 *  acme_claims_2026-08-21.csv it is the same feed, and no single regex covers both
 *  without also covering names nobody meant. Rows are usually added by attaching a file
 *  from the Inbox; this is where they are corrected or removed. */
function PatternList({
  patterns,
  onChange,
}: {
  patterns: string[];
  onChange: (patterns: string[]) => void;
}) {
  const set = (i: number, value: string) => onChange(patterns.map((p, n) => (n === i ? value : p)));

  return (
    <div className="pattern-list">
      {patterns.length === 0 && (
        <p className="panel-note">No pattern — this schema will never claim a file.</p>
      )}
      {patterns.map((pattern, i) => (
        <div className="pattern-row" key={i}>
          <input
            className="cell-input is-mono"
            value={pattern}
            spellCheck={false}
            aria-label={`Filename pattern ${i + 1}`}
            onChange={(e) => set(i, e.target.value)}
          />
          <button
            className="icon-btn is-danger"
            title="Remove this pattern"
            aria-label={`Remove pattern ${i + 1}`}
            onClick={() => onChange(patterns.filter((_, n) => n !== i))}
          >
            <Icon name="delete" />
          </button>
        </div>
      ))}
      <button className="link" onClick={() => onChange([...patterns, ''])}>+ add pattern</button>
    </div>
  );
}

function MasterPicker({
  masters,
  value,
  onChange,
}: {
  masters: MasterSchema[];
  value: number | null;
  onChange: (id: number) => void;
}) {
  const selected = masters.find((master) => master.id === value);
  const [query, setQuery] = useState(selected?.name ?? '');
  const [open, setOpen] = useState(false);
  const options = masters.filter((master) =>
    master.status === 'committed' && master.name.toLowerCase().includes(query.toLowerCase()),
  );

  useEffect(() => {
    if (!open) setQuery(selected?.name ?? '');
  }, [open, selected?.name]);

  return (
    <div className="master-picker">
      <span className="master-picker-icon" aria-hidden="true">⌕</span>
      <input
        value={query}
        placeholder="Search master schema"
        role="combobox"
        aria-expanded={open}
        aria-controls="master-schema-options"
        onFocus={() => { setOpen(true); setQuery(''); }}
        onChange={(e) => { setOpen(true); setQuery(e.target.value); }}
        onBlur={() => setOpen(false)}
      />
      {open && (
        <ul id="master-schema-options" className="master-picker-options" role="listbox">
          {options.length === 0 ? (
            <li className="master-picker-empty">No committed masters found</li>
          ) : options.map((master) => (
            <li key={master.id} role="option" aria-selected={master.id === value}>
              <button
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => { onChange(master.id); setQuery(master.name); setOpen(false); }}
              >
                {master.name}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function Metadata({
  schema,
  values,
  editing,
  schemaName,
  masters,
  onChange,
}: {
  schema: InputSchema;
  values: MetadataDraft;
  editing: boolean;
  schemaName: string;
  masters: MasterSchema[];
  onChange: (patch: Partial<MetadataDraft>) => void;
}) {
  const rows: [string, string][] = [
    ['Schema name', schemaName],
    ['Vendor', schema.vendor],
    ['Output master', schema.master_schema_name ?? 'Not selected'],
    ['Format', schema.file_format === 'csv' ? 'Delimited' : schema.file_format],
  ];
  if (schema.file_format === 'csv') rows.push(['Delimiter', schema.delimiter === '\t' ? '\\t (tab)' : (schema.delimiter ?? '—')]);
  if (schema.file_format !== 'parquet') rows.push(['Header row', schema.has_header ? 'yes' : 'no'], ['Encoding', schema.encoding], ['Skip rows', String(schema.skip_rows)]);
  rows.push([schema.file_format === 'fixed' ? 'Row width' : 'Columns', (schema.file_format === 'fixed' ? schema.row_width : schema.ncols)?.toString() ?? '—']);
  rows.push([
    schema.filename_patterns.length > 1 ? 'Filename patterns' : 'Filename pattern',
    schema.filename_patterns.join('  ·  ') || '—',
  ]);

  return (
    <div className="panel">
      <div className="panel-head">
        <h2>File metadata</h2>
      </div>
      {editing ? (
        <div className="metadata-form">
          <label className="metadata-wide">Schema name<input value={schemaName} readOnly aria-label="Generated schema name" /></label>
          <label>Vendor<input value={values.vendor} onChange={(e) => onChange({ vendor: e.target.value })} /></label>
          <label>Output master
            <MasterPicker masters={masters} value={values.master_schema_id} onChange={(master_schema_id) => onChange({ master_schema_id })} />
          </label>
          <label>Format
            <select value={values.file_format} onChange={(e) => onChange({ file_format: e.target.value as InputSchema['file_format'] })}>
              <option value="csv">Delimited</option><option value="parquet">Parquet</option><option value="fixed">Fixed width</option>
            </select>
          </label>
          {values.file_format === 'fixed' ? (
            <label>Row width<input type="number" min="1" value={values.row_width ?? ''} onChange={(e) => onChange({ row_width: Number(e.target.value) || null })} /></label>
          ) : values.file_format === 'csv' ? (
            <label>Delimiter<input value={values.delimiter ?? ''} placeholder="Optional" onChange={(e) => onChange({ delimiter: e.target.value || null })} /></label>
          ) : null}
          {values.file_format !== 'parquet' && <label>Encoding<input value={values.encoding} onChange={(e) => onChange({ encoding: e.target.value })} /></label>}
          {values.file_format !== 'parquet' && <label>Skip rows<input type="number" min="0" value={values.skip_rows} onChange={(e) => onChange({ skip_rows: Number(e.target.value) || 0 })} /></label>}
          {values.file_format !== 'fixed' && <label>Columns
            <input type="number" min="1" value={values.ncols ?? ''} onChange={(e) => onChange({ ncols: Number(e.target.value) || null })} />
          </label>}
          {values.file_format !== 'parquet' && <label className="metadata-check"><input type="checkbox" checked={values.has_header} onChange={(e) => onChange({ has_header: e.target.checked })} /> Header row</label>}
          <div className="metadata-wide">
            <span className="metadata-label">Filename patterns</span>
            <PatternList
              patterns={values.filename_patterns}
              onChange={(filename_patterns) => onChange({ filename_patterns })}
            />
          </div>
          <label className="metadata-wide">Precondition<textarea value={values.precondition_sql ?? ''} placeholder="Filter input rows (optional)" rows={3} onChange={(e) => onChange({ precondition_sql: e.target.value || null })} /></label>
        </div>
      ) : (
        <dl className="meta">
          {rows.map(([label, value]) => (
            <div key={label}><dt>{label}</dt><dd>{value}</dd></div>
          ))}
        </dl>
      )}
    </div>
  );
}

function SourceFields({
  fields,
  editing,
  fileFormat,
  onChange,
}: {
  fields: InputFieldInput[];
  editing: boolean;
  fileFormat: InputSchema['file_format'];
  onChange: (index: number, patch: Partial<InputFieldInput>) => void;
}) {
  return (
    <div className="panel">
      <div className="panel-head">
        <h2>Source columns</h2>
      </div>
      {fields.length === 0 ? (
        <p className="empty">No source columns.</p>
      ) : (
        <>
          <table className="grid source-grid"><thead><tr><th>Column</th><th>Data type</th>{fileFormat === 'fixed' && <th>Width</th>}</tr></thead>
            <tbody>{fields.map((field, index) => (
              <tr key={field.id}>
                <td>{editing ? <input className={`grid-expr${isLegalColumnName(field.name) ? '' : ' is-invalid'}`} value={field.name} title={isLegalColumnName(field.name) ? undefined : COLUMN_NAME_HINT} onChange={(e) => onChange(index, { name: e.target.value })} onBlur={(e) => onChange(index, { name: toColumnName(e.target.value) })} /> : <code>{field.name}</code>}</td>
                <td>{editing ? <select className="grid-expr" value={field.dtype_guess} onChange={(e) => onChange(index, { dtype_guess: e.target.value })}>{[...new Set([field.dtype_guess, ...SOURCE_TYPES])].map((type) => <option key={type}>{type}</option>)}</select> : field.dtype_guess}</td>
                {fileFormat === 'fixed' && <td>{editing ? <input className="grid-expr source-width" type="number" min="1" value={field.width ?? ''} onChange={(e) => onChange(index, { width: Number(e.target.value) || null })} /> : field.width ?? '—'}</td>}
              </tr>
            ))}</tbody>
          </table>
        </>
      )}
    </div>
  );
}

function CommitFooter({
  schema,
  gate,
  onCommit,
  onSave,
  busy,
  editing,
}: {
  schema: InputSchema;
  gate: GateResult | null;
  onCommit: () => void;
  onSave: () => void;
  busy: boolean;
  editing: boolean;
}) {
  if (editing) {
    return (
      <footer className="commit-bar">
        <span className="commit-note">Save changes before committing.</span>
        <button className="primary" disabled={busy} onClick={onSave}>
          {busy ? 'Saving…' : 'Save changes'}
        </button>
      </footer>
    );
  }

  if (schema.status !== 'draft') {
    return null;
  }

  const blocking: BlockingField[] = gate?.blocking ?? [];
  const needsMaster = schema.master_schema_id === null;
  return (
    <footer className="commit-bar">
      <span className="commit-note">
        {needsMaster
          ? 'Select an output master before committing.'
          : gate === null
          ? 'Checking…'
          : blocking.length === 0
            ? 'Every required field is mapped.'
            : `Warning: ${blocking.map((b) => `${b.name} (${b.reason})`).join(', ')}`}
      </span>
      <button className="primary" disabled={busy || gate === null || needsMaster} onClick={onCommit}>
        {busy ? 'Committing…' : 'Commit schema'}
      </button>
    </footer>
  );
}

/** One route, two shapes (§2.2). The dispatch lives in its own component so neither
 *  studio's hooks run conditionally. */
export default function SchemaStudio() {
  const { id } = useParams();
  const [params] = useSearchParams();
  const editing = params.get('edit') === '1';

  if (params.get('type') === 'master') {
    return <MasterStudio masterId={Number(id)} editing={editing} />;
  }
  return <InputStudio schemaId={Number(id)} editing={editing} />;
}

function InputStudio({ schemaId, editing }: { schemaId: number; editing: boolean }) {
  const navigate = useNavigate();
  const pushToast = useStore((s) => s.pushToast);

  const [schema, setSchema] = useState<InputSchema | null>(null);
  const [gate, setGate] = useState<GateResult | null>(null);
  const [metadata, setMetadata] = useState<MetadataDraft | null>(null);
  const [sourceFields, setSourceFields] = useState<InputFieldInput[]>([]);
  const [masters, setMasters] = useState<MasterSchema[]>([]);
  const [step, setStep] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const metadataDirty = schema !== null && metadata !== null
    && JSON.stringify(metadata) !== JSON.stringify(metadataDraft(schema));
  const sourceFieldsDirty = schema !== null
    && JSON.stringify(sourceFields) !== JSON.stringify(sourceFieldInputs(schema.fields));

  const loadGate = useCallback(async () => {
    setGate(await api.gate(schemaId).catch(() => null));
  }, [schemaId]);

  useEffect(() => {
    void (async () => {
      try {
        const [loaded, masterRows] = await Promise.all([api.input(schemaId), api.masters()]);
        setSchema(loaded);
        setMetadata(metadataDraft(loaded));
        setSourceFields(sourceFieldInputs(loaded.fields));
        setMasters(masterRows);
        await loadGate();
      } catch (err) {
        setError((err as ApiError).detail);
      }
    })();
  }, [schemaId, loadGate]);

  // Every save returns the whole schema, because a saved mapping moves the gate — so
  // the footer and the grid stay in step without a second round trip.
  const saveMapping = async (
    masterFieldId: number,
    body: { expression_sql?: string | null },
  ) => {
    try {
      setSchema(await api.setMapping(schemaId, masterFieldId, body));
      await loadGate();
    } catch (err) {
      pushToast({ tone: 'error', title: 'Save failed', lines: [(err as ApiError).detail], sticky: true });
    }
  };

  const acceptSaved = async (saved: InputSchema) => {
    setSchema(saved);
    setMetadata(metadataDraft(saved));
    setSourceFields(sourceFieldInputs(saved.fields));
    await loadGate();
  };

  const saveMetadata = async (): Promise<boolean> => {
    if (!metadata || !metadataDirty) return true;
    setBusy(true);
    const before = schema?.filename_patterns ?? [];
    try {
      const saved = await api.patchInput(schemaId, metadata);
      await acceptSaved(saved);
      // A pattern edit changes nothing you can see on this page — the grid, the fields
      // and the header all look identical afterwards. Say what the schema now claims,
      // or removing a name reads as the save having done nothing at all.
      const patternsMoved =
        JSON.stringify(before) !== JSON.stringify(saved.filename_patterns);
      pushToast({
        tone: 'success',
        title: 'Metadata saved',
        lines: patternsMoved
          ? [`Now claims files named ${saved.filename_patterns.join('  or  ')}`]
          : undefined,
      });
      return true;
    } catch (err) {
      pushToast({ tone: 'error', title: 'Save failed', lines: [(err as ApiError).detail], sticky: true });
      return false;
    } finally {
      setBusy(false);
    }
  };

  const saveSourceFields = async (): Promise<boolean> => {
    if (!sourceFieldsDirty) return true;
    // Same rule as the master editor: expressions reference these names directly, so
    // they have to be identifiers (§3.9). Slug what can be slugged, and stop here for
    // what cannot rather than spending a round trip on a certain rejection.
    const named = sourceFields.map((f) => ({ ...f, name: toColumnName(f.name) }));
    setSourceFields(named);
    const illegal = named.filter((f) => !isLegalColumnName(f.name));
    if (illegal.length > 0) {
      pushToast({
        tone: 'error',
        title: `Rename ${illegal.length === 1 ? 'one column' : `${illegal.length} columns`} before saving`,
        lines: [illegal.map((f) => f.name.trim() || '(unnamed)').join(', '), COLUMN_NAME_HINT],
        sticky: true,
      });
      return false;
    }
    setBusy(true);
    try {
      await acceptSaved(await api.patchInput(schemaId, { fields: named }));
      pushToast({ tone: 'success', title: 'Source columns saved' });
      return true;
    } catch (err) {
      pushToast({ tone: 'error', title: 'Save failed', lines: [(err as ApiError).detail], sticky: true });
      return false;
    } finally {
      setBusy(false);
    }
  };

  const nextStep = async () => {
    const saved = !editing || step === 2
      ? true
      : step === 0
        ? await saveMetadata()
        : await saveSourceFields();
    if (saved) setStep((current) => Math.min(current + 1, STEPS.length - 1));
  };

  const finishEditing = async () => {
    const saved = step === 0
      ? await saveMetadata()
      : step === 1
        ? await saveSourceFields()
        : true;
    if (saved) navigate(`/schema/${schemaId}`);
  };

  const commit = async () => {
    setBusy(true);
    try {
      const warnings = gate?.blocking ?? [];
      const committed = await api.commitInput(schemaId);
      await acceptSaved(committed);
      pushToast({
        tone: warnings.length ? 'warn' : 'success',
        title: `Committed ${committed.system_name}`,
        lines: warnings.length
          ? [`Warning: ${warnings.map((warning) => warning.name).join(', ')} not mapped.`]
          : [`Files matching ${committed.filename_patterns.join(' or ')} will now be claimed automatically.`],
      });
    } catch (err) {
      pushToast({ tone: 'error', title: 'Commit refused', lines: [(err as ApiError).detail], sticky: true });
    } finally {
      setBusy(false);
    }
  };

  if (error) {
    return (
      <AppShell>
        <main className="page">
          <PageHead title="Schema" />
          <p className="empty">{error}</p>
          <button className="link" onClick={() => navigate('/schemas')}>← back to schemas</button>
        </main>
      </AppShell>
    );
  }

  if (!schema) {
    return (
      <AppShell>
        <main className="page">
          <PageHead title="Schema" blurb="Loading…" />
        </main>
      </AppShell>
    );
  }

  const showFooter = editing || schema.status === 'draft';

  return (
    <AppShell>
      <main className={`page${showFooter ? ' has-footer' : ''}`}>
        <PageHead
          title="Input Schema"
          blurb={`Vendor ${schema.vendor} · ${schema.mappings.length} target fields`}
        >
          <StatusPill status={schema.status} />
          {schema.status !== 'archived' && (
            <button
              className="link"
              onClick={() => editing ? void finishEditing() : navigate(`/schema/${schemaId}?edit=1`)}
            >
              {editing ? 'Save & done' : <><Icon name="edit" /> edit</>}
            </button>
          )}
          <button className="link" onClick={() => navigate('/schemas')}>← all schemas</button>
        </PageHead>

        <nav className="studio-steps" aria-label="Schema sections">
          {STEPS.map((label, index) => (
            <button key={label} className={step === index ? 'is-active' : ''} onClick={() => setStep(index)}>
              <span>{index + 1}</span>{label}
            </button>
          ))}
        </nav>

        <div className="studio-section">
          {step === 0 && metadata && (
            <Metadata
              schema={schema}
              values={metadata}
              editing={editing}
              schemaName={schemaNamePreview(schema, metadataDirty)}
              masters={masters}
              onChange={(patch) => setMetadata((current) => current ? { ...current, ...patch } : current)}
            />
          )}
          {step === 1 && (
            <SourceFields
              fields={sourceFields}
              editing={editing}
              fileFormat={metadata?.file_format ?? schema.file_format}
              onChange={(index, patch) => setSourceFields((current) => current.map((field, i) => i === index ? { ...field, ...patch } : field))}
            />
          )}
          {step === 2 && <MappingGrid schema={schema} onSave={saveMapping} editable={editing} />}
        </div>

        <div className="studio-step-actions">
          <button className="link" disabled={step === 0} onClick={() => setStep((current) => current - 1)}>← Previous</button>
          <button className="link" disabled={busy || step === STEPS.length - 1} onClick={() => void nextStep()}>{busy ? 'Saving…' : 'Next →'}</button>
        </div>
      </main>

      {showFooter && <CommitFooter
        schema={schema}
        gate={gate}
        onCommit={() => void commit()}
        onSave={() => void finishEditing()}
        busy={busy}
        editing={editing}
      />}
    </AppShell>
  );
}
