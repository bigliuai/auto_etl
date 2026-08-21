// Route: /jobs — stage 3. One run per matched file (§3.11, §4).
//
// A matched file is a complete run request: it already names the committed input schema
// that can read it. The button therefore only sends the inbox-file id; the backend is
// the single source of truth for both the input path and the schema selection.

import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AppShell, PageHead, STAGES } from '../components/common/AppShell';
import { StatusPill } from '../components/common/StatusPill';
import { EmptyState } from '../components/common/EmptyState';
import { RowSkeleton } from '../components/common/Skeleton';
import { inbox, jobs } from '../lib/api';
import { useStore } from '../store';
import type { ApiError, InboxFile, Job } from '../lib/types';

const STEPS = ['import', 'precondition', 'map', 'validate', 'export'];

export default function Jobs() {
  const navigate = useNavigate();
  const pushToast = useStore((s) => s.pushToast);
  const [ready, setReady] = useState<InboxFile[]>([]);
  const [recentJobs, setRecentJobs] = useState<Job[]>([]);
  const [jobsByFile, setJobsByFile] = useState<Record<number, Job>>({});
  const [starting, setStarting] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);

  const refresh = useCallback(async () => {
    const [files, existingJobs] = await Promise.all([inbox.files(200), jobs.list(200)]);
    const latestByFile: Record<number, Job> = {};
    // `/jobs` is newest-first. Keep the first run for a file so a refresh cannot make
    // a second click create a duplicate while the first one is still running.
    for (const job of existingJobs) {
      if (job.inbox_file_id !== null && latestByFile[job.inbox_file_id] === undefined) {
        latestByFile[job.inbox_file_id] = job;
      }
    }
    setReady(files.filter((file) => file.status === 'matched'));
    setRecentJobs(existingJobs);
    setJobsByFile(latestByFile);
  }, []);

  useEffect(() => {
    void refresh()
      .catch((err: ApiError) => {
        pushToast({ tone: 'error', title: 'Could not load jobs', lines: [err.detail], sticky: true });
      })
      // Both panels are fed by the one fetch, so one flag clears both skeletons —
      // including on failure, where the toast is the answer and the placeholders
      // would otherwise sweep forever.
      .finally(() => setLoading(false));
  }, [pushToast, refresh]);

  const start = async (file: InboxFile) => {
    setStarting(file.id);
    try {
      const job = await jobs.run({ inbox_file_id: file.id });
      setJobsByFile((current) => ({ ...current, [file.id]: job }));
      setRecentJobs((current) => [job, ...current]);
      pushToast({
        tone: 'success',
        title: `Started ${file.original_filename}`,
        lines: [`Job #${job.id} is ${job.status}.`],
      });
    } catch (err) {
      pushToast({
        tone: 'error',
        title: `Could not start ${file.original_filename}`,
        lines: [(err as ApiError).detail],
        sticky: true,
      });
    } finally {
      setStarting(null);
    }
  };

  return (
    <AppShell>
      <main className="page">
        <PageHead title="Jobs" blurb={STAGES[2].blurb} />

        <section className="panel">
          <div className="panel-head">
            <h2>Ready to run</h2>
            <span className="panel-note">matched files, one job each</span>
          </div>
          {loading ? (
            <RowSkeleton rows={2} label="Loading files ready to run" />
          ) : ready.length === 0 ? (
            <EmptyState
              glyph="📄"
              title="Nothing is ready to run"
              actions={
                <button className="link" onClick={() => navigate('/')}>
                  Go to Ingest →
                </button>
              }
            >
              A file lands here once a committed schema claims it. Add one on Ingest,
              and if nothing claims it, draft a schema for it on Schemas.
            </EmptyState>
          ) : (
            <ul className="row-list">
              {ready.map((file) => {
                const job = jobsByFile[file.id];
                return (
                  <li key={file.id} className="row">
                    <div className="row-main">
                      <span className="row-title">{file.original_filename}</span>
                      <span className="row-sub">
                        matched by {file.match_method} · schema #{file.input_schema_id}
                      </span>
                    </div>
                    {job ? (
                      <>
                        <span className="job-id">Job #{job.id}</span>
                        <StatusPill status={job.status} />
                        <button className="link" onClick={() => navigate(`/job/${job.id}`)}>
                          View run →
                        </button>
                      </>
                    ) : (
                      <button
                        className="primary"
                        disabled={starting === file.id}
                        onClick={() => void start(file)}
                      >
                        {starting === file.id ? 'Starting…' : 'Run job'}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        <section className="panel">
          <div className="panel-head">
            <h2>Recent runs</h2>
            <span className="panel-note">newest first</span>
          </div>
          {loading ? <RowSkeleton rows={3} label="Loading recent runs" /> : recentJobs.length === 0 ? (
            <EmptyState glyph="⚙" title="No runs yet">
              Every run you start appears here with its current status, newest first.
            </EmptyState>
          ) : (
            <ul className="row-list">
              {recentJobs.slice(0, 8).map((job) => (
                <li key={job.id} className="row">
                  <div className="row-main">
                    <span className="row-title">{job.filename}</span>
                    <span className="row-sub">Job #{job.id} · {job.schema_name ?? `schema #${job.input_schema_id}`}</span>
                  </div>
                  <StatusPill status={job.status} />
                  <button className="link" onClick={() => navigate(`/job/${job.id}`)}>View run →</button>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="panel">
          <div className="panel-head">
            <h2>What runs here</h2>
            <span className="panel-note">the per-job state machine (§4)</span>
          </div>
          <ol className="step-strip">
            {STEPS.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
          <p className="empty">
            Each step writes a <code>job_events</code> row as it goes. If a run stops, its state and
            error remain attached to the job for the recovery flow.
          </p>
        </section>
      </main>
    </AppShell>
  );
}
