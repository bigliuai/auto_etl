// Route: /schemas — stage 2. What a vendor file is read as, and what it becomes.
//
// Three sections in the order the work happens: the files nobody claimed (the reason
// you came here), the input schemas that do the claiming, and the master schemas they
// map into. A file that matched needs nothing from this page, which is why matched
// files are counted and not listed.

import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { AppShell, PageHead, STAGES } from '../components/common/AppShell';
import { AttachForm } from '../components/inbox/AttachForm';
import { RowActions } from '../components/common/RowActions';
import { EmptyState } from '../components/common/EmptyState';
import { RowSkeleton } from '../components/common/Skeleton';
import { StatusPill } from '../components/common/StatusPill';
import { inbox, schemas as api } from '../lib/api';
import { useStore } from '../store';
import type { ApiError, InboxFile, InputSchema, MasterSchema } from '../lib/types';

/** "comma-delimited, 4 cols" — the same half-sentence §2.1 puts on a feed card. */
function describe(file: InboxFile): string {
  const fp = file.fingerprint;
  if (!fp) return 'unreadable';
  if (fp.ext === 'parquet') return `parquet, ${fp.ncols} cols`;
  if (fp.row_width) return `fixed-width, ${fp.row_width} chars/row`;
  if (!fp.delimiter) return 'single column';
  const names: Record<string, string> = { '\t': 'tab', '|': 'pipe', ',': 'comma', ';': 'semicolon' };
  return `${names[fp.delimiter] ?? 'delimited'}-delimited, ${fp.ncols} cols`;
}

function DraftForm({
  file,
  masters,
  onDrafted,
}: {
  file: InboxFile;
  masters: MasterSchema[];
  onDrafted: (schema: InputSchema) => void;
}) {
  // The filename gives us a sensible initial vendor; File metadata remains the place
  // to correct it after the draft opens.
  const vendor = file.original_filename.split(/[_.-]/)[0].toLowerCase();
  const [masterId, setMasterId] = useState<number | null>(masters[0]?.id ?? null);
  const [busy, setBusy] = useState(false);
  const pushToast = useStore((s) => s.pushToast);

  const submit = async () => {
    setBusy(true);
    try {
      onDrafted(await api.fromFile(file.id, vendor, masterId));
    } catch (err) {
      pushToast({ tone: 'error', title: 'Could not draft', lines: [(err as ApiError).detail], sticky: true });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="draft-form">
      {masters.length === 0 ? (
        <p className="panel-note">
          No committed master schema yet. Create this draft now, then select an output master before committing.
        </p>
      ) : (
        <label>
        Output master
        <select value={masterId ?? ''} onChange={(e) => setMasterId(e.target.value ? Number(e.target.value) : null)}>
          <option value="">Choose later</option>
          {masters.map((m) => (
            <option key={m.id} value={m.id}>
              {m.name}
            </option>
          ))}
        </select>
      </label>
      )}
      <button className="primary" onClick={() => void submit()} disabled={busy}>
        {busy ? 'Drafting…' : 'Draft schema'}
      </button>
    </div>
  );
}

export default function Schemas() {
  const navigate = useNavigate();
  const [files, setFiles] = useState<InboxFile[]>([]);
  const [inputs, setInputs] = useState<InputSchema[]>([]);
  const [masters, setMasters] = useState<MasterSchema[]>([]);
  const [openFile, setOpenFile] = useState<number | null>(null);
  const [attachFile, setAttachFile] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<number | null>(null);
  const [creatingMaster, setCreatingMaster] = useState(false);
  const pushToast = useStore((s) => s.pushToast);
  const [params, setParams] = useSearchParams();

  const refresh = useCallback(async () => {
    const [f, i, m] = await Promise.all([inbox.files(200), api.inputs(), api.masters()]);
    setFiles(f);
    setInputs(i);
    setMasters(m);
    setLoading(false);
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // `?draft=<file id>` — the Inbox links a file straight to its own form here rather
  // than dropping you at the top of the page to find it. Waits for the files to load,
  // then consumes the parameter so a later Cancel is not undone by a re-render.
  const draftParam = params.get('draft');
  useEffect(() => {
    if (!draftParam || loading) return;
    const wanted = Number(draftParam);
    if (files.some((f) => f.id === wanted && f.match_method === 'none')) {
      setOpenFile(wanted);
      document.getElementById(`draft-${wanted}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
    setParams((next) => {
      next.delete('draft');
      return next;
    }, { replace: true });
  }, [draftParam, loading, files, setParams]);

  // Committed inputs follow the same review cycle as masters: an edit moves them
  // back to draft, then the user commits again. Archived inputs stay historical.
  const inputEditReason = (status: string) =>
    status === 'archived'
      ? 'Archived — superseded by a newer version, and kept because old jobs reference it'
      : undefined;

  // Deleting a published input would make past runs harder to audit, so that remains
  // draft-only even though committed schemas can now be edited.
  const inputDeleteReason = (status: string) =>
    status === 'draft'
      ? undefined
      : status === 'archived'
        ? 'Archived — superseded by a newer version, and kept because old jobs reference it'
        : 'Committed schemas cannot be deleted';

  // Masters are always editable — the server syncs fields by id, so an edit cannot
  // orphan the mappings pointing at them. Deletion is the one thing dependents block:
  // `input_schemas.master_schema_id` is ON DELETE RESTRICT, and nothing sensible is
  // left of a schema whose target format is gone.
  const masterUndeletable = (master: MasterSchema) =>
    master.dependent_input_schemas > 0
      ? `${master.dependent_input_schemas} input schema(s) map into this shape — delete or re-target them first`
      : undefined;

  const remove = async (kind: 'input' | 'master', id: number, name: string) => {
    setBusy(id);
    try {
      await (kind === 'input' ? api.deleteInput(id) : api.deleteMaster(id));
      pushToast({ tone: 'success', title: `Deleted ${name}` });
      await refresh();
    } catch (err) {
      pushToast({
        tone: 'error',
        title: 'Could not delete',
        lines: [(err as ApiError).detail],
        sticky: true,
      });
    } finally {
      setBusy(null);
    }
  };

  const createMaster = async () => {
    setCreatingMaster(true);
    try {
      const master = await api.createMaster({ name: 'new_master', fields: [] });
      navigate(`/schema/${master.id}?type=master&edit=1`);
    } catch (err) {
      pushToast({ tone: 'error', title: 'Could not create master schema', lines: [(err as ApiError).detail], sticky: true });
    } finally {
      setCreatingMaster(false);
    }
  };

  // 'none' is the deterministic matcher saying nobody claimed this — the queue this
  // page exists to drain. Until the draft agent lands (slice 4) it is drained by hand.
  const unclaimed = files.filter((f) => f.match_method === 'none');
  const matched = files.filter((f) => f.status === 'matched').length;
  const committedMasters = masters.filter((m) => m.status === 'committed');
  const startInputDraft = () => {
    if (unclaimed[0]) setOpenFile(unclaimed[0].id);
    document.getElementById('waiting-for-schema')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  };

  return (
    <AppShell>
      <main className="page">
        <PageHead title="Schemas" blurb={STAGES[1].blurb} />

        <section id="waiting-for-schema" className="panel">
          <div className="panel-head">
            <h2>Waiting for a schema</h2>
            <span className="panel-note">
              {matched} file{matched === 1 ? '' : 's'} matched automatically
            </span>
          </div>

          {loading ? (
            <RowSkeleton rows={2} label="Loading files waiting for a schema" />
          ) : unclaimed.length === 0 ? (
            <EmptyState glyph="🧩" title="Nothing waiting">
              Every file added so far was claimed by a committed schema.
            </EmptyState>
          ) : (
            <ul className="row-list">
              {unclaimed.map((file) => (
                <li key={file.id} id={`draft-${file.id}`} className="row">
                  <div className="row-main">
                    <span className="row-title">{file.original_filename}</span>
                    <span className="row-sub">{describe(file)}</span>
                  </div>
                  {/* The same two ways out the Ingest list offers, in the same order:
                      an existing schema already reads this shape, or nothing does. */}
                  <button
                    className="link"
                    onClick={() => {
                      setOpenFile(null);
                      setAttachFile(attachFile === file.id ? null : file.id);
                    }}
                  >
                    {attachFile === file.id ? 'Cancel' : 'Attach to schema →'}
                  </button>
                  <button
                    className="link"
                    onClick={() => {
                      setAttachFile(null);
                      setOpenFile(openFile === file.id ? null : file.id);
                    }}
                  >
                    {openFile === file.id ? 'Cancel' : 'Draft schema →'}
                  </button>
                  {attachFile === file.id && (
                    <AttachForm
                      file={file}
                      schemas={inputs}
                      waiting={unclaimed}
                      onAttached={() => { setAttachFile(null); void refresh(); }}
                    />
                  )}
                  {openFile === file.id && (
                    <DraftForm
                      file={file}
                      masters={committedMasters}
                      onDrafted={(schema) => navigate(`/schema/${schema.id}?edit=1`)}
                    />
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="panel">
          <div className="panel-head">
            <h2>Input schemas</h2>
            <div className="panel-actions">
              <span className="panel-note">how one vendor's file is read</span>
              <button
                className="add-schema"
                aria-label="New input schema"
                title="New input schema"
                onClick={startInputDraft}
              >
                +
              </button>
            </div>
          </div>
          {loading ? (
            <RowSkeleton rows={3} label="Loading input schemas" />
          ) : inputs.length === 0 ? (
            <EmptyState glyph="🧩" title="No input schemas yet">
              An input schema is how one vendor's file is read. Draft one from a file
              waiting above, or use <strong>+</strong> to start from scratch.
            </EmptyState>
          ) : (
            <ul className="row-list">
              {inputs.map((schema) => (
                <li key={schema.id} className="row is-clickable" onClick={() => navigate(`/schema/${schema.id}`)}>
                  <div className="row-main">
                    <span className="row-title">
                      {schema.system_name ?? `${schema.vendor} (draft)`}
                    </span>
                    <span className="row-sub">
                      {schema.file_format}
                      {schema.ncols ? ` · ${schema.ncols} cols` : ''}
                      {schema.filename_patterns.length > 0
                        ? ` · ${schema.filename_patterns[0]}${
                            schema.filename_patterns.length > 1
                              ? ` +${schema.filename_patterns.length - 1} more`
                              : ''
                          }`
                        : ''}
                    </span>
                  </div>
                  <StatusPill status={schema.status} />
                  <RowActions
                    busy={busy === schema.id}
                    subject={schema.system_name ?? `${schema.vendor} draft`}
                    editReason={inputEditReason(schema.status)}
                    deleteReason={inputDeleteReason(schema.status)}
                    onView={() => navigate(`/schema/${schema.id}`)}
                    onEdit={() => navigate(`/schema/${schema.id}?edit=1`)}
                    onDelete={() =>
                      void remove('input', schema.id, schema.system_name ?? `${schema.vendor} draft`)
                    }
                  />
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="panel">
          <div className="panel-head">
            <h2>Master schemas</h2>
            <div className="panel-actions">
              <span className="panel-note">the target formats every input maps into</span>
              <button
                className="add-schema"
                aria-label="New master schema"
                title="New master schema"
                disabled={creatingMaster}
                onClick={() => void createMaster()}
              >
                {creatingMaster ? '…' : '+'}
              </button>
            </div>
          </div>
          {loading ? (
            <RowSkeleton rows={2} label="Loading master schemas" />
          ) : masters.length === 0 ? (
            <EmptyState glyph="🗂" title="No master schemas yet">
              A master schema is the target format every input maps into. Use{' '}
              <strong>+</strong> above to describe your first one.
            </EmptyState>
          ) : (
            <ul className="row-list">
              {masters.map((master) => (
                <li
                  key={master.id}
                  className="row is-clickable"
                  onClick={() => navigate(`/schema/${master.id}?type=master`)}
                >
                  <div className="row-main">
                    <span className="row-title">{master.name}</span>
                    <span className="row-sub">
                      {master.fields.length} fields ·{' '}
                      {master.fields.filter((f) => f.required).length} required
                      {master.description ? ` · ${master.description}` : ''}
                    </span>
                  </div>
                  <StatusPill status={master.status} />
                  <RowActions
                    busy={busy === master.id}
                    subject={master.name}
                    /* Descriptions are agent context, not contract — always editable.
                       Only the structural half of the editor locks (§3.7). */
                    deleteReason={masterUndeletable(master)}
                    onView={() => navigate(`/schema/${master.id}?type=master`)}
                    onEdit={() => navigate(`/schema/${master.id}?type=master&edit=1`)}
                    onDelete={() => void remove('master', master.id, master.name)}
                  />
                </li>
              ))}
            </ul>
          )}
        </section>
      </main>
    </AppShell>
  );
}
