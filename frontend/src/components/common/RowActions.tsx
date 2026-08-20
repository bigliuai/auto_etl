// View / edit / delete for one row of a schema list.
//
// Edit and delete are disabled rather than hidden on a committed schema, with the
// reason in the tooltip. Hiding them would leave someone wondering where the button
// went; disabling them teaches the rule — committed is frozen, corrections go through
// a new version (§3.8).
//
// Delete confirms inline instead of through window.confirm: the browser dialog says
// nothing about *what* is being deleted, and a schema is not a thing to remove on a
// mis-click.

import { useState } from 'react';

interface Props {
  onView: () => void;
  onEdit?: () => void;
  onDelete?: () => void;
  /** Why edit is unavailable. Present ⇒ disabled, with this as the tooltip. */
  editReason?: string;
  /** Why delete is unavailable. Separate from `editReason` because they diverge: a
   *  master in use can still be re-described, but it cannot be removed. */
  deleteReason?: string;
  busy?: boolean;
}

export function RowActions({ onView, onEdit, onDelete, editReason, deleteReason, busy }: Props) {
  const [confirming, setConfirming] = useState(false);

  if (confirming) {
    return (
      <span className="row-actions is-confirming" onClick={(e) => e.stopPropagation()}>
        <span className="confirm-label">Delete?</span>
        <button
          className="icon-btn is-danger"
          disabled={busy}
          onClick={() => {
            setConfirming(false);
            onDelete?.();
          }}
        >
          Yes
        </button>
        <button className="icon-btn" disabled={busy} onClick={() => setConfirming(false)}>
          Cancel
        </button>
      </span>
    );
  }

  return (
    <span className="row-actions" onClick={(e) => e.stopPropagation()}>
      <button className="icon-btn" title="View" aria-label="View" onClick={onView}>
        👁
      </button>
      <button
        className="icon-btn"
        title={editReason ?? 'Edit'}
        aria-label="Edit"
        disabled={Boolean(editReason) || !onEdit || busy}
        onClick={() => onEdit?.()}
      >
        ✎
      </button>
      <button
        className="icon-btn is-danger"
        title={deleteReason ?? 'Delete'}
        aria-label="Delete"
        disabled={Boolean(deleteReason) || !onDelete || busy}
        onClick={() => setConfirming(true)}
      >
        🗑
      </button>
    </span>
  );
}

export default RowActions;
