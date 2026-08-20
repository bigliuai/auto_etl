// Route: / — file picker + activity feed + stat chips (§2.1)
//
// Stage 1 of the nav: everything starts by pointing the system at a path. The feed lives
// here rather than on its own tab because §2.1 makes it the Inbox's spine — it is the
// running story of what happened to the files you added, including the matches stage 2
// made without you.

import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ActivityFeed } from '../components/inbox/ActivityFeed';
import { FilePicker } from '../components/inbox/FilePicker';
import { AppShell, PageHead, STAGES } from '../components/common/AppShell';
import { StatusPill } from '../components/common/StatusPill';
import { inbox } from '../lib/api';
import { useStore } from '../store';
import type { ApiError, InboxFile } from '../lib/types';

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
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);

  const refresh = useCallback(async () => {
    await Promise.all([loadFeed(), inbox.files(200).then(setFiles)]);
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
          <span className="stat-chip">
            Files: <strong>{files.length}</strong>
          </span>
          <span className="stat-chip">
            Matched: <strong>{matched}</strong>
          </span>
          {/* A count that is also the way to act on it — the queue lives on Schemas. */}
          {unclaimed > 0 && (
            <button className="stat-chip is-action" onClick={() => navigate('/schemas')}>
              Need a schema: <strong>{unclaimed}</strong> →
            </button>
          )}
        </PageHead>

        <FilePicker onAdded={() => void refresh()} />

        <section className="panel">
          <div className="panel-head">
            <h2>Inbox files</h2>
            <span className="panel-note">{files.length} total</span>
          </div>
          {files.length === 0 ? (
            <p className="empty">No files ingested yet.</p>
          ) : (
            <ul className="row-list">
              {files.map((file) => (
                <li key={file.id} className="row">
                  <div className="row-main">
                    <span className="row-title">{file.original_filename}</span>
                    <span className="row-sub">{describeFile(file)}</span>
                  </div>
                  <StatusPill status={file.status} />
                  {file.input_schema_id && (
                    <button className="link" onClick={() => navigate(`/schema/${file.input_schema_id}`)}>
                      View schema →
                    </button>
                  )}
                  {confirmDelete === file.id ? (
                    <span className="row-actions is-confirming">
                      <span className="confirm-label">Remove?</span>
                      <button className="icon-btn is-danger" disabled={deleting === file.id} onClick={() => void removeFile(file)}>
                        Yes
                      </button>
                      <button className="icon-btn" disabled={deleting === file.id} onClick={() => setConfirmDelete(null)}>
                        Cancel
                      </button>
                    </span>
                  ) : (
                    <button
                      className="icon-btn is-danger"
                      title="Remove from inbox"
                      aria-label={`Remove ${file.original_filename} from inbox`}
                      disabled={deleting === file.id}
                      onClick={() => setConfirmDelete(file.id)}
                    >
                      🗑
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
