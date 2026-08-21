// View / edit / delete for one row of a schema list.
//
// Edit and delete are disabled rather than hidden on a committed schema, with the
// reason in the tooltip. Hiding them would leave someone wondering where the button
// went; disabling them teaches the rule — committed is frozen, corrections go through
// a new version (§3.8).
//
// Delete confirms inline instead of through window.confirm — see ConfirmInline for
// why, and for the copy the Inbox list uses for the same gesture.

import { useState } from 'react';
import { ConfirmInline } from './ConfirmInline';
import { Icon } from './Icon';

interface Props {
  /** What delete would remove, named out loud in the confirm. */
  subject: string;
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

export function RowActions({ subject, onView, onEdit, onDelete, editReason, deleteReason, busy }: Props) {
  const [confirming, setConfirming] = useState(false);

  if (confirming) {
    return (
      <ConfirmInline
        verb="Delete"
        subject={subject}
        busy={busy}
        onConfirm={() => {
          setConfirming(false);
          onDelete?.();
        }}
        onCancel={() => setConfirming(false)}
      />
    );
  }

  return (
    <span className="row-actions" onClick={(e) => e.stopPropagation()}>
      <button className="icon-btn" title="View" aria-label="View" onClick={onView}>
        <Icon name="view" />
      </button>
      <button
        className="icon-btn"
        title={editReason ?? 'Edit'}
        aria-label="Edit"
        disabled={Boolean(editReason) || !onEdit || busy}
        onClick={() => onEdit?.()}
      >
        <Icon name="edit" />
      </button>
      <button
        className="icon-btn is-danger"
        title={deleteReason ?? 'Delete'}
        aria-label="Delete"
        disabled={Boolean(deleteReason) || !onDelete || busy}
        onClick={() => setConfirming(true)}
      >
        <Icon name="delete" />
      </button>
    </span>
  );
}

export default RowActions;
