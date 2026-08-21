// The one inline confirm for a destructive row action.
//
// Not window.confirm: the browser dialog cannot name *what* is about to go, and a
// schema is not a thing to lose on a mis-click. This existed twice — once in
// RowActions, once in the Inbox list — so it lives in one place now, with the thing
// both copies were missing. On screen the row above says which file this is about;
// read aloud, a button labelled "Yes" says nothing at all, so each one names its
// subject.

interface Props {
  /** Shown as "Delete?" and spoken as "Delete acme_claims.csv". */
  verb: string;
  /** What is about to be acted on. */
  subject: string;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export function ConfirmInline({ verb, subject, busy, onConfirm, onCancel }: Props) {
  return (
    <span className="row-actions is-confirming" onClick={(e) => e.stopPropagation()}>
      <span className="confirm-label" aria-hidden>
        {verb}?
      </span>
      <button
        className="icon-btn is-danger"
        disabled={busy}
        aria-label={`${verb} ${subject}`}
        onClick={onConfirm}
      >
        Yes
      </button>
      <button
        className="icon-btn"
        disabled={busy}
        aria-label={`Keep ${subject}`}
        onClick={onCancel}
      >
        Cancel
      </button>
    </span>
  );
}

export default ConfirmInline;
