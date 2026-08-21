// Reverse-chronological card list (§2.1), filterable by a search bar. Cards are
// `events` rows — the same table the audit trail reads, so this is one build for two
// spec boxes.

import { useMemo, useState } from 'react';
import { useStore } from '../../store';
import { EmptyState } from '../common/EmptyState';
import { CardSkeleton } from '../common/Skeleton';
import { FeedCard } from './FeedCard';

export function ActivityFeed() {
  const { feedEvents, feedCursor, feedLoading, loadMoreFeed } = useStore();
  const [query, setQuery] = useState('');

  // Client-side because `summary` already contains everything §2.1 says the bar
  // matches on — vendor, schema name, status, filename. Server-side search waits
  // until the feed is longer than a page or two.
  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return feedEvents;
    return feedEvents.filter((e) => e.summary.toLowerCase().includes(q));
  }, [feedEvents, query]);

  return (
    <section className="feed">
      <div className="feed-head">
        <h2>Activity</h2>
        <input
          className="feed-search"
          placeholder="Filter…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>

      {/* The first load has nothing to say yet — "Nothing yet" while the fetch is
          still out is the one sentence guaranteed to be wrong on a busy account. */}
      {feedLoading && feedEvents.length === 0 ? (
        <CardSkeleton cards={3} label="Loading activity" />
      ) : visible.length === 0 ? (
        <EmptyState glyph={feedEvents.length === 0 ? '📄' : '🔎'} title={feedEvents.length === 0 ? 'Nothing has happened yet' : 'No cards match that filter'}>
          {feedEvents.length === 0
            ? 'Pick a file above. Everything AutoETL does to it — matching, drafting, running, exporting — is recorded here.'
            : `Nothing in the feed mentions “${query.trim()}”.`}
        </EmptyState>
      ) : (
        <ul className="feed-list">
          {visible.map((e) => (
            <FeedCard key={e.id} event={e} />
          ))}
        </ul>
      )}

      {feedCursor !== null && !query && (
        <button className="feed-more" disabled={feedLoading} onClick={() => void loadMoreFeed()}>
          {feedLoading ? 'Loading…' : 'Load more'}
        </button>
      )}
    </section>
  );
}

export default ActivityFeed;
