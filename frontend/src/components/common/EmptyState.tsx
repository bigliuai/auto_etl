// What a panel says when its list has nothing in it.
//
// The old version was one dim sentence in the corner: true, but it left the reader
// exactly where they started. An empty list is a question — so this answers it, with
// what would be here and the click that puts something here.

import type { ReactNode } from 'react';

interface Props {
  /** Optional single glyph. Matches the feed's vocabulary: 📄 files, ⚙ jobs, 🧩 schemas. */
  glyph?: string;
  title: string;
  /** The explanation: why it is empty, and what fills it. */
  children?: ReactNode;
  /** The way out. Usually a link to the stage that produces these rows. */
  actions?: ReactNode;
}

export function EmptyState({ glyph, title, children, actions }: Props) {
  return (
    <div className="empty-state">
      {glyph && (
        <span className="empty-state-glyph" aria-hidden>
          {glyph}
        </span>
      )}
      <h3>{title}</h3>
      {children && <p>{children}</p>}
      {actions && <div className="empty-state-actions">{actions}</div>}
    </div>
  );
}

export default EmptyState;
