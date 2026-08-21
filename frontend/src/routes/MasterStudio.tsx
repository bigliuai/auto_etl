// Master-schema mode of /schema/:id (?type=master) — §2.2's other half.
//
// A master schema is the shape everything else aims at: its fields are the columns of
// the exported parquet, the rows of every mapping grid, and the patterns VALIDATE
// checks against (§3.7). So the page is read-only until you say otherwise — `?edit=1`,
// which the list's edit control links to — and then everything is editable, including on a master
// that input schemas already map into.
//
// That last part works because the server syncs fields by id rather than replacing the
// list: a rename, a retype, a reorder all leave `mappings.master_field_id` pointing
// where it pointed. Removing a field does drop the mappings aimed at it, which is the
// only thing it could mean.
//
// Saving is not publishing. A structural change to a committed master reverts it to
// draft; it becomes a target again when you commit it.

import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AppShell, PageHead } from '../components/common/AppShell';
import { Icon } from '../components/common/Icon';
import { StatusPill } from '../components/common/StatusPill';
import { schemas as api } from '../lib/api';
import { COLUMN_NAME_HINT, isLegalColumnName, toColumnName } from '../lib/columnName';
import { useStore } from '../store';
import type { ApiError, MasterFieldInput, MasterSchema } from '../lib/types';

const BLANK: MasterFieldInput = {
  name: '',
  dtype: 'VARCHAR',
  regex: null,
  required: false,
  example_value: null,
  description: null,
};

const TYPE_OPTIONS = [
  'VARCHAR',
  'INTEGER',
  'BIGINT',
  'DECIMAL(18,2)',
  'DOUBLE',
  'BOOLEAN',
  'DATE',
  'TIMESTAMP',
  'JSON',
];

/** Carries `id` through, which is what lets the server edit in place instead of
 *  replacing the list. A field with no id is a new one. */
function toInputs(master: MasterSchema): MasterFieldInput[] {
  return master.fields.map((f) => ({
    id: f.id,
    name: f.name,
    description: f.description,
    dtype: f.dtype,
    regex: f.regex,
    required: f.required,
    example_value: f.example_value,
  }));
}

/** A name that is typed but unusable. Empty is not an error here — an unfinished new
 *  field is a normal intermediate state, and the API's own `min_length` is the backstop. */
function nameError(name: string): boolean {
  return name.trim() !== '' && !isLegalColumnName(name);
}

function FieldRow({
  label,
  editing,
  value,
  placeholder,
  mono,
  multiline,
  onChange,
}: {
  label: string;
  editing: boolean;
  value: string | null;
  placeholder?: string;
  mono?: boolean;
  multiline?: boolean;
  onChange: (value: string | null) => void;
}) {
  return (
    <div className="field-row">
      <span className="field-label">{label}</span>
      {editing ? (
        multiline ? (
          <textarea
            className="cell-input description-input"
            value={value ?? ''}
            spellCheck
            placeholder={placeholder}
            rows={3}
            onChange={(e) => onChange(e.target.value || null)}
          />
        ) : (
          <input
            className={`cell-input${mono ? ' is-mono' : ''}`}
            value={value ?? ''}
            spellCheck={!mono}
            placeholder={placeholder}
            onChange={(e) => onChange(e.target.value || null)}
          />
        )
      ) : (
        <span className={mono ? 'mono-dim' : 'desc-text'}>{value || '—'}</span>
      )}
    </div>
  );
}

function TypeField({
  editing,
  value,
  onChange,
}: {
  editing: boolean;
  value: string;
  onChange: (value: string) => void;
}) {
  const options = TYPE_OPTIONS.includes(value) ? TYPE_OPTIONS : [value, ...TYPE_OPTIONS];

  return (
    <div className="field-row">
      <span className="field-label">Type</span>
      {editing ? (
        <select className="cell-input type-select" value={value} onChange={(e) => onChange(e.target.value)}>
          {options.map((option) => <option key={option} value={option}>{option}</option>)}
        </select>
      ) : (
        <code className="mono-dim">{value}</code>
      )}
    </div>
  );
}

export default function MasterStudio({ masterId, editing }: { masterId: number; editing: boolean }) {
  const navigate = useNavigate();
  const pushToast = useStore((s) => s.pushToast);

  const [master, setMaster] = useState<MasterSchema | null>(null);
  const [fields, setFields] = useState<MasterFieldInput[]>([]);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void (async () => {
      try {
        const row = await api.master(masterId);
        setMaster(row);
        setFields(toInputs(row));
        setName(row.name);
        setDescription(row.description ?? '');
      } catch (err) {
        setError((err as ApiError).detail);
      }
    })();
  }, [masterId]);

  const committed = master?.status === 'committed';
  const showFooter = editing || !committed;

  const patch = <K extends keyof MasterFieldInput>(i: number, key: K, value: MasterFieldInput[K]) =>
    setFields(fields.map((f, n) => (n === i ? { ...f, [key]: value } : f)));

  const move = (i: number, by: number) => {
    const to = i + by;
    if (to < 0 || to >= fields.length) return;
    const next = [...fields];
    [next[i], next[to]] = [next[to], next[i]];
    setFields(next);
  };

  const save = async () => {
    // Blur normalises names as you go, but Save can be reached without ever leaving the
    // last input — and a name slugging cannot rescue (empty, or leading with a digit)
    // never normalises at all. Catch both here: the alternative is a round trip that
    // comes back as one toast listing every rejected field at once, after the whole
    // form is filled in.
    const named = fields.map((f) => ({ ...f, name: toColumnName(f.name) }));
    setFields(named);
    const illegal = named.filter((f) => !isLegalColumnName(f.name));
    if (illegal.length > 0) {
      pushToast({
        tone: 'error',
        title: `Rename ${illegal.length === 1 ? 'one field' : `${illegal.length} fields`} before saving`,
        lines: [illegal.map((f) => f.name.trim() || '(unnamed)').join(', '), COLUMN_NAME_HINT],
        sticky: true,
      });
      return;
    }

    setBusy(true);
    try {
      const saved = await api.patchMaster(masterId, {
        name,
        description: description || null,
        fields: named,
      });
      setMaster(saved);
      setFields(toInputs(saved));
      pushToast({
        tone: 'success',
        title: `Saved ${saved.name}`,
        lines:
          committed && saved.status === 'draft'
            ? ['Reverted to draft — commit it to make it a target again.']
            : undefined,
      });
      // Saving finishes the edit step. In view mode a draft exposes its Commit
      // button, and the header keeps the return path to the schema list visible.
      navigate(`/schema/${masterId}?type=master`);
    } catch (err) {
      pushToast({ tone: 'error', title: 'Save failed', lines: [(err as ApiError).detail], sticky: true });
    } finally {
      setBusy(false);
    }
  };

  const commit = async () => {
    setBusy(true);
    try {
      const done = await api.commitMaster(masterId);
      setMaster(done);
      pushToast({
        tone: 'success',
        title: `Committed ${done.name}`,
        lines: ['Input schemas can target it.'],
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
          <PageHead title="Master schema" />
          <p className="empty">{error}</p>
          <button className="link" onClick={() => navigate('/schemas')}>← back to schemas</button>
        </main>
      </AppShell>
    );
  }

  if (!master) {
    return (
      <AppShell>
        <main className="page">
          <PageHead title="Master schema" blurb="Loading…" />
        </main>
      </AppShell>
    );
  }

  return (
    <AppShell>
      <main className={`page${showFooter ? ' has-footer' : ''}`}>
        <PageHead
          title={master.name}
          blurb={`${fields.length} fields · ${fields.filter((f) => f.required).length} required`}
        >
          <StatusPill status={master.status} />
          <button
            className="link"
            onClick={() => editing ? void save() : navigate(`/schema/${masterId}?type=master&edit=1`)}
          >
            {editing ? 'Save & done' : <><Icon name="edit" /> edit</>}
          </button>
          <button className="link" onClick={() => navigate('/schemas')}>← all schemas</button>
        </PageHead>

        <div className="panel">
          <div className="panel-head">
            <h2>Definition</h2>
          </div>
          <div className="definition-body">
            <FieldRow
              label="Name"
              editing={editing}
              value={editing ? name : master.name}
              placeholder="Schema name"
              onChange={(v) => setName(v ?? '')}
            />
            <FieldRow
              label="Description"
              editing={editing}
              value={editing ? description : master.description}
              placeholder="Description"
              multiline
              onChange={(v) => setDescription(v ?? '')}
            />
          </div>
        </div>

        <div className="panel">
          <div className="panel-head">
            <h2>Fields</h2>
            <span className="panel-note">{fields.length} total</span>
          </div>

          <ul className="field-cards">
            {fields.map((field, i) => (
              <li className="field-card" key={field.id ?? `new-${i}`}>
                <div className="field-card-head">
                  <span className="field-ord">{i + 1}</span>
                  {editing ? (
                    // Slugged on blur rather than on every keystroke: "Full Name" has
                    // to survive being half-typed, and normalising mid-word eats the
                    // trailing space that is about to become the underscore.
                    <input
                      className={`cell-input field-name-input${nameError(field.name) ? ' is-invalid' : ''}`}
                      value={field.name}
                      spellCheck={false}
                      placeholder="Field name"
                      onChange={(e) => patch(i, 'name', e.target.value)}
                      onBlur={(e) => patch(i, 'name', toColumnName(e.target.value))}
                    />
                  ) : (
                    <code className="field-name">{field.name}</code>
                  )}
                  {editing && nameError(field.name) && (
                    <span className="field-name-hint">{COLUMN_NAME_HINT}</span>
                  )}

                  {editing ? (
                    <label className="field-required">
                      <input
                        type="checkbox"
                        checked={field.required}
                        onChange={(e) => patch(i, 'required', e.target.checked)}
                      />
                      required
                    </label>
                  ) : (
                    field.required && <span className="pill pill-warn">required</span>
                  )}

                  {editing && (
                    <span className="field-card-tools">
                      <button className="icon-btn" title="Move up" onClick={() => move(i, -1)}>↑</button>
                      <button className="icon-btn" title="Move down" onClick={() => move(i, 1)}>↓</button>
                      <button
                        className="icon-btn is-danger"
                        title="Remove this field — any mapping aimed at it goes too"
                        onClick={() => setFields(fields.filter((_, n) => n !== i))}
                      >
                        <Icon name="delete" />
                      </button>
                    </span>
                  )}
                </div>

                <div className="field-card-body">
                  <FieldRow
                    label="Description"
                    editing={editing}
                    value={field.description ?? null}
                    placeholder="Description"
                    multiline
                    onChange={(v) => patch(i, 'description', v)}
                  />
                  <TypeField
                    editing={editing}
                    value={field.dtype}
                    onChange={(v) => patch(i, 'dtype', v)}
                  />
                  <FieldRow
                    label="Regex"
                    editing={editing}
                    value={field.regex ?? null}
                    placeholder="Validation rule (optional)"
                    mono
                    onChange={(v) => patch(i, 'regex', v)}
                  />
                  <FieldRow
                    label="Example"
                    editing={editing}
                    value={field.example_value ?? null}
                    placeholder="Example"
                    mono
                    onChange={(v) => patch(i, 'example_value', v)}
                  />
                </div>
              </li>
            ))}
          </ul>

          {editing && (
            <div className="panel-foot">
              <button className="link" onClick={() => setFields([...fields, { ...BLANK }])}>
                + add field
              </button>
            </div>
          )}
        </div>
      </main>

      {showFooter && (
        <footer className="commit-bar">
          {editing && <span className="commit-note">Unsaved changes</span>}
          <span className="commit-actions">
          {editing && (
            <button className="primary" disabled={busy} onClick={() => void save()}>
              {busy ? 'Saving…' : 'Save changes'}
              </button>
            )}
            {!committed && !editing && (
              <button className="primary" disabled={busy || fields.length === 0} onClick={() => void commit()}>
                Commit master
              </button>
            )}
          </span>
        </footer>
      )}
    </AppShell>
  );
}
