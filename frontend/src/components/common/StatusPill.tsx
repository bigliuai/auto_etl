// Job status pill.
//
// Also serves schema status and inbox-file status: they are different vocabularies
// (§3.14) but the same visual job — one word, one colour, readable at a glance in a
// list. Anything unrecognised renders neutral rather than throwing, because the enum
// catalogue grows a slice at a time.

const TONES: Record<string, string> = {
  // schemas (§3.6, §3.8)
  draft: 'warn',
  committed: 'ok',
  archived: 'dim',

  // inbox files (§3.5)
  received: 'dim',
  fingerprinted: 'warn',
  matched: 'ok',
  drafting: 'busy',
  needs_review: 'warn',
  duplicate: 'dim',
  rejected: 'bad',

  // jobs (§3.11) — listed now so the Jobs page needs no edit here
  scheduled: 'dim',
  queued: 'dim',
  running: 'busy',
  paused: 'warn',
  interrupted: 'bad',
  finished: 'ok',
  failed: 'bad',
  cancelled: 'dim',
};

export function StatusPill({ status }: { status: string }) {
  return (
    <span className={`pill pill-${TONES[status] ?? 'dim'}`}>{status.replace(/_/g, ' ')}</span>
  );
}

export default StatusPill;
