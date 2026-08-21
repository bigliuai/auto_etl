// Route: /output — a compact, navigable list of completed exports.

import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AppShell, PageHead, STAGES } from '../components/common/AppShell';
import { StatusPill } from '../components/common/StatusPill';
import { EmptyState } from '../components/common/EmptyState';
import { RowSkeleton } from '../components/common/Skeleton';
import { jobs } from '../lib/api';
import type { ApiError, Job } from '../lib/types';

export default function Output() {
  const navigate = useNavigate();
  const [runs, setRuns] = useState<Job[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    void jobs.list(200).then((all) => {
      setRuns(all.filter((job) => job.status === 'finished' && !job.output_purged_at));
      setError(null);
    }).catch((err: ApiError) => setError(err.detail))
      .finally(() => setLoading(false));
  }, []);

  return (
    <AppShell>
      <main className="page">
        <PageHead title="Output" blurb={STAGES[3].blurb}>
          <button className="link" onClick={() => navigate('/jobs')}>← Jobs</button>
        </PageHead>
        {error && <p className="empty">{error}</p>}
        <section className="panel">
          <div className="panel-head">
            <h2>Finished runs</h2>
            <span className="panel-note">
              {loading ? '…' : `${runs.length} export${runs.length === 1 ? '' : 's'} · newest first`}
            </span>
          </div>
          {loading ? (
            <RowSkeleton rows={3} label="Loading finished runs" />
          ) : runs.length === 0 ? (
            <EmptyState
              glyph="⚙"
              title="Nothing exported yet"
              actions={
                <button className="link" onClick={() => navigate('/jobs')}>
                  Go to Jobs →
                </button>
              }
            >
              A run that reaches export lands here with its clean, validated data and a
              sample you can read before anyone downstream does.
            </EmptyState>
          ) : (
            <ul className="row-list">
              {runs.map((job) => (
                <li key={job.id}>
                  <button className="output-row" onClick={() => navigate(`/output/${job.id}`)}>
                    <span className="row-main">
                      <span className="row-title">{job.filename}</span>
                      <span className="row-sub">Job #{job.id} · {job.rows_out ?? 0} rows · {job.schema_name ?? `schema #${job.input_schema_id}`}</span>
                    </span>
                    <StatusPill status={job.status} />
                    <span className="output-row-action">Open preview →</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </section>
      </main>
    </AppShell>
  );
}
