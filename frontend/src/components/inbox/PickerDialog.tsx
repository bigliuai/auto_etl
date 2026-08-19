// The file/folder chooser (§2.1), drawn as a modal so it reads like an OS file dialog.
//
// It has to be ours rather than the native one: `<input type="file">` and the File
// System Access API both hand JavaScript bytes and a bare filename, never an absolute
// path, so neither can express "the file already on this box". Drawing it also means
// files and folders live in one list — the native dialog makes you commit to
// file-mode or folder-mode before it opens.
//
// Single click selects, double click (or the chevron) enters. The confirm button
// follows the selection, so there is always exactly one obvious action.

import { useCallback, useEffect, useRef, useState } from 'react';
import { fs } from '../../lib/api';
import type { ApiError, DirListing } from '../../lib/types';

export interface Picked {
  path: string;
  isDir: boolean;
  recursive: boolean;
}

interface Props {
  onCancel: () => void;
  onConfirm: (picked: Picked) => void;
  busy?: boolean;
  /** A rejected /inbox/add, shown here because the offending choice is still on screen. */
  error?: string | null;
}

type Selection = { path: string; name: string; isDir: boolean } | null;

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Breadcrumb segments, stopping at whichever root contains this path — there is
 *  nothing above a root to navigate to. */
function crumbs(path: string, roots: string[]): { label: string; path: string }[] {
  const root = roots.find((r) => path === r || path.startsWith(`${r}/`));
  if (!root) return [{ label: path, path }];

  const out = [{ label: root.split('/').filter(Boolean).pop() ?? root, path: root }];
  const rest = path.slice(root.length).split('/').filter(Boolean);
  let acc = root;
  for (const seg of rest) {
    acc = `${acc}/${seg}`;
    out.push({ label: seg, path: acc });
  }
  return out;
}

export function PickerDialog({ onCancel, onConfirm, busy = false, error: addError = null }: Props) {
  const [listing, setListing] = useState<DirListing | null>(null);
  const [selected, setSelected] = useState<Selection>(null);
  const [recursive, setRecursive] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);

  const browse = useCallback(async (path?: string) => {
    setError(null);
    setSelected(null);           // a stale selection from another folder is a footgun
    try {
      setListing(await fs.list(path));
    } catch (err) {
      setError((err as ApiError).detail);
    }
  }, []);

  useEffect(() => {
    void browse();
  }, [browse]);

  useEffect(() => {
    dialogRef.current?.focus();
  }, [listing]);

  function confirm(explicit?: Selection) {
    if (busy) return;
    // Double-click fires in the same batch as the click that sets `selected`, so this
    // closure would still see the previous selection. Callers that know the row pass it.
    const pick = explicit ?? selected;
    if (pick) {
      onConfirm({ path: pick.path, isDir: pick.isDir, recursive: pick.isDir && recursive });
    } else if (listing) {
      onConfirm({ path: listing.path, isDir: true, recursive });
    }
  }

  function onKeyDown(e: React.KeyboardEvent) {
    if (e.key === 'Escape') onCancel();
    if (e.key === 'Enter') {
      // Enter on a folder enters it, matching every file dialog ever shipped.
      if (selected?.isDir) void browse(selected.path);
      else confirm();
    }
  }

  const confirmLabel = selected
    ? `Add “${selected.name}${selected.isDir ? '/' : ''}”`
    : 'Add this folder';

  const folderish = !selected || selected.isDir;

  return (
    <div className="dialog-backdrop" onMouseDown={onCancel}>
      <div
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Choose a file or folder"
        tabIndex={-1}
        ref={dialogRef}
        onKeyDown={onKeyDown}
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="dialog-head">
          <nav className="dialog-crumbs">
            {listing &&
              crumbs(listing.path, listing.roots).map((c, i, all) => (
                <span key={c.path}>
                  <button
                    className="crumb"
                    disabled={i === all.length - 1}
                    onClick={() => void browse(c.path)}
                  >
                    {c.label}
                  </button>
                  {i < all.length - 1 && <span className="crumb-sep">/</span>}
                </span>
              ))}
          </nav>
        </header>

        <div className="dialog-body">
          {listing && listing.roots.length > 1 && (
            <aside className="dialog-roots">
              {listing.roots.map((r) => (
                <button
                  key={r}
                  className={`dialog-root${listing.path.startsWith(r) ? ' is-active' : ''}`}
                  onClick={() => void browse(r)}
                >
                  {r.split('/').filter(Boolean).pop() ?? r}
                </button>
              ))}
            </aside>
          )}

          <ul className="dialog-list">
            {listing?.dirs.map((d) => {
              const isSel = selected?.path === d.path;
              return (
                <li
                  key={d.path}
                  className={`dialog-row${isSel ? ' is-selected' : ''}`}
                  onClick={() => setSelected({ path: d.path, name: d.name, isDir: true })}
                  onDoubleClick={() => void browse(d.path)}
                >
                  <span className="dialog-glyph">📁</span>
                  <span className="dialog-name">{d.name}</span>
                  <button
                    className="dialog-enter"
                    title={`Open ${d.name}`}
                    onClick={(e) => {
                      e.stopPropagation();
                      void browse(d.path);
                    }}
                  >
                    ▸
                  </button>
                </li>
              );
            })}

            {listing?.files.map((f) => {
              const isSel = selected?.path === f.path;
              return (
                <li
                  key={f.path}
                  className={`dialog-row${isSel ? ' is-selected' : ''}`}
                  onClick={() => setSelected({ path: f.path, name: f.name, isDir: false })}
                  onDoubleClick={() => confirm({ path: f.path, name: f.name, isDir: false })}
                >
                  <span className="dialog-glyph">📄</span>
                  <span className="dialog-name">{f.name}</span>
                  <span className="dialog-size">{formatSize(f.size_bytes)}</span>
                </li>
              );
            })}

            {listing && listing.dirs.length === 0 && listing.files.length === 0 && (
              <li className="dialog-empty">This folder is empty.</li>
            )}
          </ul>
        </div>

        {(error ?? addError) && <p className="dialog-error">{error ?? addError}</p>}

        <footer className="dialog-foot">
          <label className={`dialog-recursive${folderish ? '' : ' is-off'}`}>
            <input
              type="checkbox"
              checked={recursive}
              disabled={!folderish}
              onChange={(e) => setRecursive(e.target.checked)}
            />
            include subfolders
          </label>
          <button className="dialog-cancel" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
          <button className="dialog-confirm" onClick={() => confirm()} disabled={busy || !listing}>
            {busy ? 'Adding…' : confirmLabel}
          </button>
        </footer>
      </div>
    </div>
  );
}

export default PickerDialog;
