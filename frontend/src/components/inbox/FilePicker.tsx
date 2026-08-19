// The Inbox's intake control (§2.1): one button that opens the chooser, and a toast
// reporting what the add did.
//
// Never uploads bytes — the browser cannot see a real filesystem path, so PickerDialog
// browses the server's own disk via GET /fs/list and this posts the chosen path to
// /inbox/add. Files are referenced where they lie; nothing is copied.

import { useState } from 'react';
import { inbox } from '../../lib/api';
import { useStore } from '../../store';
import type { AddResult, ApiError, Fingerprint, ToastInput } from '../../lib/types';
import { PickerDialog, type Picked } from './PickerDialog';

const DELIMITER_NAMES: Record<string, string> = {
  '\t': 'tab',
  '|': 'pipe',
  ',': 'comma',
  ';': 'semicolon',
};

/** "comma-delimited, 4 cols" — the same half-sentence §2.1 puts on a feed card. */
function describe(fp: Fingerprint | null): string | null {
  if (!fp) return null;
  if (fp.ext === 'parquet') return `parquet, ${fp.ncols} cols`;
  if (fp.row_width) return `fixed-width, ${fp.row_width} chars/row`;
  if (!fp.delimiter) return 'single column';
  const name = DELIMITER_NAMES[fp.delimiter] ?? 'delimited';
  return `${name}-delimited${fp.ncols ? `, ${fp.ncols} cols` : ''}${fp.encoding === 'latin-1' ? ' · latin-1' : ''}`;
}

function basename(path: string): string {
  return path.split('/').filter(Boolean).pop() ?? path;
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`;
}

/** One add, as a notification. A folder reports counts; a single file reports itself. */
export function toastFor(result: AddResult, isDir: boolean): ToastInput {
  const { added, duplicates, rejected } = result;

  if (!isDir) {
    const file = added[0];
    if (file) {
      const detail = describe(file.fingerprint);
      return {
        tone: 'success',
        title: `Added ${file.original_filename}`,
        lines: detail ? [detail] : undefined,
      };
    }
    if (duplicates.length) {
      return {
        tone: 'warn',
        title: 'Already added',
        lines: [`${basename(duplicates[0].path)} has the same contents as a file already in the inbox.`],
      };
    }
    const bad = rejected[0];
    return {
      tone: 'error',
      sticky: true,
      title: `Couldn’t read ${basename(bad?.path ?? result.source_path)}`,
      lines: bad ? [bad.reason] : undefined,
    };
  }

  const folder = basename(result.source_path);
  const lines: string[] = [];
  if (duplicates.length) {
    lines.push(`${plural(duplicates.length, 'file')} already added — identical contents, skipped.`);
  }
  if (rejected.length) {
    lines.push(`${plural(rejected.length, 'file')} could not be read: ${rejected.map((r) => `${basename(r.path)} (${r.reason})`).join(', ')}`);
  }

  if (added.length) {
    return {
      tone: rejected.length ? 'warn' : 'success',
      title: `Added ${plural(added.length, 'file')} from ${folder}`,
      lines,
      sticky: rejected.length > 0,
    };
  }

  if (result.scanned === 0) {
    return {
      tone: 'warn',
      title: `No files in ${folder}`,
      lines: ['Subfolders are skipped unless “include subfolders” is ticked.'],
    };
  }

  return {
    tone: rejected.length && !duplicates.length ? 'error' : 'warn',
    title: `Nothing new in ${folder}`,
    lines: lines.length ? lines : [`All ${plural(result.scanned, 'file')} were already added.`],
    sticky: rejected.length > 0,
  };
}

export function FilePicker({ onAdded }: { onAdded: () => void }) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pushToast = useStore((s) => s.pushToast);

  async function add({ path, isDir, recursive }: Picked) {
    setBusy(true);
    setError(null);
    try {
      const result = await inbox.add(path, recursive);
      setOpen(false);
      pushToast(toastFor(result, isDir));
      onAdded();
    } catch (err) {
      // A rejected request is shown in the dialog, where the offending choice still is.
      setError((err as ApiError).detail);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="intake">
      <div className="intake-bar">
        <button className="intake-choose" onClick={() => setOpen(true)}>
          Choose file or folder…
        </button>
        <span className="intake-hint">
          Files are read where they are. Nothing is copied or moved.
        </span>
      </div>

      {open && (
        <PickerDialog
          busy={busy}
          error={error}
          onCancel={() => {
            setError(null);
            setOpen(false);
          }}
          onConfirm={(p) => void add(p)}
        />
      )}
    </section>
  );
}

export default FilePicker;
