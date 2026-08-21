// Placeholder rows for a list whose fetch is still out.
//
// Every list here had two states where it needed three: it rendered "No files ingested
// yet" while the request was still in flight, so the first thing an inbox with twelve
// files in it said was that it was empty. These stand in until the answer arrives, in
// the shape of the row they are about to become, so nothing jumps when it does.
//
// The bars are hidden from assistive tech and one live region speaks instead: the
// shape is the entire point on screen and means nothing at all read aloud.

export function RowSkeleton({ rows = 3, label = 'Loading' }: { rows?: number; label?: string }) {
  return (
    <>
      <span className="sr-only" role="status">
        {label}…
      </span>
      <ul className="row-list" aria-hidden>
        {Array.from({ length: rows }, (_, i) => (
          <li key={i} className="skeleton-row">
            <span className="skeleton-main">
              {/* Staggered widths — equal bars read as a table, not as pending text. */}
              <span className="skeleton-bar" style={{ width: `${46 - i * 7}%` }} />
              <span className="skeleton-bar is-sub" style={{ width: `${30 - i * 5}%` }} />
            </span>
            <span className="skeleton-bar is-pill" />
          </li>
        ))}
      </ul>
    </>
  );
}

export default RowSkeleton;

/** The feed's shape rather than a list's: free-standing cards, not rows in a panel. */
export function CardSkeleton({ cards = 3, label = 'Loading' }: { cards?: number; label?: string }) {
  return (
    <>
      <span className="sr-only" role="status">
        {label}…
      </span>
      <ul className="feed-list" aria-hidden>
        {Array.from({ length: cards }, (_, i) => (
          <li key={i} className="feed-card">
            <span className="skeleton-bar is-glyph" />
            <span className="skeleton-main">
              <span className="skeleton-bar" style={{ width: `${72 - i * 11}%` }} />
              <span className="skeleton-bar is-sub" style={{ width: `${34 - i * 6}%` }} />
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}
