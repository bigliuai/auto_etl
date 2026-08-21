// The "this file belongs to that schema" correction, shared by the two pages that show
// an unclaimed file: the Ingest list and the Schemas queue. One component because the
// two are the same act — the pages differ only in what else is on screen around it.

import { useState } from 'react';
import { inbox } from '../../lib/api';
import { useStore } from '../../store';
import type { ApiError, InboxFile, InputSchema } from '../../lib/types';


/** Claim a file for a schema whose filename pattern does not recognise it (§3.5's
 *  `match_method='human'`).
 *
 *  Only schemas that read this exact structure are offered: a human may correct a name,
 *  but nobody may declare that a pipe-delimited file is readable by a comma schema. The
 *  server checks the same thing — this is so the list never shows a choice that fails.
 *
 *  Adding the pattern is a second, separate promise. Attaching settles one file;
 *  the pattern decides every file that arrives afterwards, so it is opt-in and
 *  editable rather than something the dialog does quietly. */
export function AttachForm({
  file,
  schemas,
  waiting,
  onAttached,
}: {
  file: InboxFile;
  schemas: InputSchema[];
  /** The other unclaimed files, so the form can say what else this pattern picks up. */
  waiting: InboxFile[];
  onAttached: (schema: InputSchema) => void;
}) {
  const fits = schemas.filter(
    (s) => s.status === 'committed' && s.structure_fingerprint === file.structure_fingerprint,
  );
  const [schemaId, setSchemaId] = useState<number | null>(fits[0]?.id ?? null);
  const [pattern, setPattern] = useState(file.suggested_filename_pattern ?? '');
  const [learn, setLearn] = useState(true);
  const [busy, setBusy] = useState(false);
  const pushToast = useStore((s) => s.pushToast);

  if (file.structure_fingerprint === null) {
    // Not the same statement as "no schema fits": a headerless delimited file has no
    // structural factor at all, so nothing can ever claim it on evidence (§3.8).
    return (
      <p className="panel-note attach-form">
        This file has no structural fingerprint — no header row and no fixed width — so
        no schema can be matched to it on evidence.
      </p>
    );
  }

  if (fits.length === 0) {
    return (
      <p className="panel-note attach-form">
        No committed schema reads this shape ({file.structure_fingerprint}). Draft one
        from the Schemas page instead.
      </p>
    );
  }

  // Only counts files this schema could actually read: a name rule never overrides the
  // structural evidence, so a same-named file of another shape would still not be taken.
  const alsoClaims = (() => {
    if (!learn || !pattern.trim()) return [];
    let rule: RegExp;
    try {
      rule = new RegExp(`^(?:${pattern.replace(/^\^/, '').replace(/\$$/, '')})$`);
    } catch {
      return [];                       // half-typed regex: say nothing rather than guess
    }
    return waiting.filter(
      (f) => f.id !== file.id
        && f.structure_fingerprint === file.structure_fingerprint
        && rule.test(f.original_filename),
    );
  })();

  const submit = async () => {
    if (schemaId === null) return;
    setBusy(true);
    try {
      const schema = await inbox.attach(file.id, schemaId, learn ? pattern : null);
      pushToast({
        tone: 'success',
        title: `${file.original_filename} → ${schema.system_name}`,
        lines: learn
          ? [`${schema.system_name} now also claims files matching ${pattern}`]
          : undefined,
      });
      onAttached(schema);
    } catch (err) {
      pushToast({ tone: 'error', title: 'Could not attach', lines: [(err as ApiError).detail], sticky: true });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="attach-form">
      <label className="attach-field">
        Schema
        <select
          value={schemaId ?? ''}
          onChange={(e) => setSchemaId(e.target.value ? Number(e.target.value) : null)}
        >
          {fits.map((s) => (
            <option key={s.id} value={s.id}>{s.system_name ?? s.vendor}</option>
          ))}
        </select>
      </label>

      {/* The pattern field keeps its place in the line whether or not it is in use, so
          ticking the box does not reshuffle everything to its right. */}
      <label className="attach-field is-grow">
        Filename pattern
        <input
          className="is-mono"
          value={pattern}
          spellCheck={false}
          disabled={!learn}
          placeholder="Not saved"
          onChange={(e) => setPattern(e.target.value)}
        />
      </label>

      <button className="primary" disabled={busy || schemaId === null} onClick={() => void submit()}>
        {busy ? 'Attaching…' : 'Attach'}
      </button>

      <label className="attach-learn">
        <input type="checkbox" checked={learn} onChange={(e) => setLearn(e.target.checked)} />
        Claim future files named like this too
      </label>

      {/* Only the retroactive part is worth saying: a new pattern also sweeps up
          whatever is already in the queue, which is the one effect the label does
          not imply. */}
      {learn ? (
        alsoClaims.length > 0 && (
          <p className="attach-note">
            Also claims {alsoClaims.length} file{alsoClaims.length === 1 ? '' : 's'}
            {' '}already waiting:{' '}
            <span className="mono-dim">
              {alsoClaims.slice(0, 3).map((f) => f.original_filename).join(', ')}
              {alsoClaims.length > 3 ? ` +${alsoClaims.length - 3} more` : ''}
            </span>
          </p>
        )
      ) : (
        <p className="attach-note">
          Only this file is attached. The next delivery named like it lands back here.
        </p>
      )}
    </div>
  );
}

export default AttachForm;
