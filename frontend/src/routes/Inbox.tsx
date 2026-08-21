// Route: / — file picker + activity feed + stat chips (§2.1)
//
// Stage 1 of the nav: everything starts by pointing the system at a path. The feed lives
// here rather than on its own tab because §2.1 makes it the Inbox's spine — it is the
// running story of what happened to the files you added, including the matches stage 2
// made without you.

import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ActivityFeed } from '../components/inbox/ActivityFeed';
import { ConfirmInline } from '../components/common/ConfirmInline';
import { Icon } from '../components/common/Icon';
import { EmptyState } from '../components/common/EmptyState';
import { RowSkeleton } from '../components/common/Skeleton';
import { AttachForm } from '../components/inbox/AttachForm';
import { FilePicker } from '../components/inbox/FilePicker';
import { AppShell, PageHead, STAGES } from '../components/common/AppShell';
import { StatusPill } from '../components/common/StatusPill';
import { inbox, schemas as schemaApi } from '../lib/api';
import { useStore } from '../store';
import type { ApiError, InboxFile, InputSchema } from '../lib/types';

function describeFile(file: InboxFile): string {
  const fp = file.fingerprint;
  if (!fp) return 'Unreadable';
  if (fp.ext === 'parquet') return `Parquet · ${fp.ncols ?? 0} columns`;
  if (fp.row_width) return `Fixed width · ${fp.row_width} characters`;
  const delimiters: Record<string, string> = { ',': 'Comma delimited', '\t': 'Tab delimited', '|': 'Pipe delimited', ';': 'Semicolon delimited' };
  return `${delimiters[fp.delimiter ?? ''] ?? 'Delimited'} · ${fp.ncols ?? 0} columns`;
}

export default function Inbox() {
  const loadFeed = useStore((s) => s.loadFeed);
  const pushToast = useStore((s) => s.pushToast);
  const navigate = useNavigate();
  const [files, setFiles] = useState<InboxFile[]>([]);
  const [loading, setLoading] = useState(true);
  const [inputs, setInputs] = useState<InputSchema[]>([]);
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [attaching, setAttaching] = useState<number | null>(null);

  const refresh = useCallback(async () => {
    try {
      await Promise.all([
        loadFeed(),
        inbox.files(200).then(setFiles),
        // Only needed by the attach dialog, but fetched with the list so opening it
        // does not stall on a request.
        schemaApi.inputs().then(setInputs).catch(() => setInputs([])),
      ]);
    } finally {
      // In `finally` so a failed fetch stops the skeleton too. A list that spins
      // forever is a worse answer than an empty one.
      setLoading(false);
    }
  }, [loadFeed]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const matched = files.filter((f) => f.status === 'matched').length;
  const unclaimed = files.filter((f) => f.match_method === 'none').length;

  const removeFile = async (file: InboxFile) => {
    setDeleting(file.id);
    try {
      await inbox.delete(file.id);
      setConfirmDelete(null);
      pushToast({ tone: 'success', title: `Removed ${file.original_filename} from inbox` });
      await refresh();
    } catch (err) {
      pushToast({ tone: 'error', title: 'Could not remove file', lines: [(err as ApiError).detail], sticky: true });
    } finally {
      setDeleting(null);
    }
  };

  return (
    <AppShell>
      <main className="page inbox">
        <PageHead title="Ingest" blurb={STAGES[0].blurb}>
          {/* An unknown count renders as an em dash rather than 0 — "Files: 0" for the
              half-second before the fetch lands is a statement, and a false one. */}
          <span className="stat-chip">
            Files: <strong>{loading ? '—' : files.length}</strong>
          </span>
          <span className="stat-chip">
            Matched: <strong>{loading ? '—' : matched}</strong>
          </span>
          {/* A count that is also the way to act on it — the queue lives on Schemas. */}
          {!loading && unclaimed > 0 && (
            <button className="stat-chip is-action" onClick={() => navigate('/schemas')}>
              Need a schema: <strong>{unclaimed}</strong> →
            </button>
          )}
        </PageHead>

        <FilePicker onAdded={() => void refresh()} />

        <section className="panel">
          <div className="panel-head">
            <h2>Inbox files</h2>
            <span className="panel-note">{loading ? '…' : `${files.length} total`}</span>
          </div>
          {loading ? (
            <RowSkeleton rows={3} label="Loading inbox files" />
          ) : files.length === 0 ? (
            <EmptyState glyph="📄" title="Nothing ingested yet">
              Use <strong>Choose file or folder</strong> above to point AutoETL at a path
              on this machine. Nothing is uploaded and nothing is copied.
            </EmptyState>
          ) : (
            <ul className="row-list">
              {files.map((file) => (
                <li key={file.id} className="row">
                  <div className="row-main">
                    <span className="row-title">{file.original_filename}</span>
                    <span className="row-sub">{describeFile(file)}</span>
                  </div>
                  <StatusPill status={file.status} />
                  {file.input_schema_id ? (
                    <button className="link" onClick={() => navigate(`/schema/${file.input_schema_id}`)}>
                      View schema →
                    </button>
                  ) : (
                    // Nothing claimed this file, so the row would otherwise be a dead
                    // end: a status pill and no way to act on it. The drafting itself
                    // stays on Schemas — stage 2 owns it, and one copy of that form is
                    // enough — so this is a link to the file's own row there.
                    file.match_method === 'none' && (
                      <>
                        {/* Two ways out of the same dead end: this file is a feed
                            nobody has described yet, or one an existing schema would
                            claim if its name were recognised. */}
                        <button
                          className="link"
                          onClick={() => setAttaching(attaching === file.id ? null : file.id)}
                        >
                          {attaching === file.id ? 'Cancel' : 'Attach to schema →'}
                        </button>
                        <button className="link" onClick={() => navigate(`/schemas?draft=${file.id}`)}>
                          Draft schema →
                        </button>
                      </>
                    )
                  )}
                  {attaching === file.id && (
                    <AttachForm
                      file={file}
                      schemas={inputs}
                      waiting={files.filter((f) => f.match_method === 'none')}
                      onAttached={() => { setAttaching(null); void refresh(); }}
                    />
                  )}
                  {confirmDelete === file.id ? (
                    <ConfirmInline
                      verb="Remove"
                      subject={file.original_filename}
                      busy={deleting === file.id}
                      onConfirm={() => void removeFile(file)}
                      onCancel={() => setConfirmDelete(null)}
                    />
                  ) : (
                    <button
                      className="icon-btn is-danger"
                      title="Remove from inbox"
                      aria-label={`Remove ${file.original_filename} from inbox`}
                      disabled={deleting === file.id}
                      onClick={() => setConfirmDelete(file.id)}
                    >
                      <Icon name="delete" />
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>

        <ActivityFeed />
      </main>
    </AppShell>
  );
}
