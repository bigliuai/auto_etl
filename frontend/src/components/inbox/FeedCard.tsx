// One activity-feed card (§2.1). The body is `summary`, pre-rendered by the backend at
// insert (§3.4) — this component chooses a glyph and a relative time, and formats nothing.

import type { FeedEvent } from '../../lib/types';

const GLYPHS: Record<string, string> = {
  file: '📄',
  job: '⚙',
  input_schema: '🧩',
  master_schema: '🗂',
  mapping: '↦',
  field: '·',
  session: '🔑',
  settings: '⚙',
};

function relativeTime(iso: string): string {
  const then = new Date(iso).getTime();
  const secs = Math.max(0, Math.round((Date.now() - then) / 1000));
  if (secs < 60) return 'just now';
  if (secs < 3600) return `${Math.floor(secs / 60)}m ago`;
  if (secs < 86400) return `${Math.floor(secs / 3600)}h ago`;
  return new Date(iso).toLocaleDateString();
}

export function FeedCard({ event }: { event: FeedEvent }) {
  const rejected = typeof event.detail?.reason === 'string';

  return (
    <li className={`feed-card${rejected ? ' feed-card-warn' : ''}`}>
      <span className="feed-glyph">{GLYPHS[event.object_type] ?? '•'}</span>
      <div className="feed-body">
        <p className="feed-summary">{event.summary}</p>
        {typeof event.detail?.path === 'string' && (
          <code className="feed-path">{event.detail.path}</code>
        )}
      </div>
      <time className="feed-time" dateTime={event.ts} title={event.ts}>
        {relativeTime(event.ts)}
      </time>
    </li>
  );
}

export default FeedCard;
