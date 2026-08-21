// Route: /output/:id — one finished export and its generated sample.

import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { AppShell, PageHead } from '../components/common/AppShell';
import { StatusPill } from '../components/common/StatusPill';
import { jobs } from '../lib/api';
import { useStore } from '../store';
import type { ApiError, Job, JobSample } from '../lib/types';

export default function OutputDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const pushToast = useStore((s) => s.pushToast);
  const jobId = Number(id);
  const [job, setJob] = useState<Job | null>(null);
  const [sample, setSample] = useState<JobSample | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmPurge, setConfirmPurge] = useState(false);
  const [purging, setPurging] = useState(false);

  const load = useCallback(async () => {
    if (!Number.isInteger(jobId) || jobId < 1) {
      setError('That output id is invalid.');
      return;
    }
    try {
      const nextJob = await jobs.get(jobId);
      if (nextJob.output_purged_at) {
        setJob(nextJob);
        setSample(null);
        setError('The generated files for this run have been removed. The job history is still available.');
        return;
      }
      if (nextJob.status !== 'finished') {
        setJob(nextJob);
        setSample(null);
        setError('This run has not produced an export yet.');
        return;
      }
      const nextSample = await jobs.sample(jobId);
      setJob(nextJob);
      setSample(nextSample);
      setError(null);
    } catch (err) {
      setError((err as ApiError).detail);
    }
  }, [jobId]);

  useEffect(() => { void load(); }, [load]);

  const purge = async () => {
    if (!job) return;
    setPurging(true);
    try {
      await jobs.purgeOutput(job.id);
      pushToast({
        tone: 'success',
        title: `Removed generated files for job #${job.id}`,
        lines: ['The job timeline and audit record were kept.'],
      });
      navigate('/output');
    } catch (err) {
      pushToast({
        tone: 'error',
        title: 'Could not remove generated files',
        lines: [(err as ApiError).detail],
        sticky: true,
      });
    } finally {
      setPurging(false);
    }
  };

  return (
    <AppShell>
      <main className="page">
        <PageHead title={job ? job.filename : 'Output'} blurb="A generated, validated export.">
          <button className="link" onClick={() => navigate('/output')}>← Output</button>
          {job && <StatusPill status={job.status} />}
        </PageHead>
        {error ? <section className="panel"><p className="empty">{error}</p></section> : !job || !sample ? <p className="empty">Loading export…</p> : <>
          <section className="panel">
            <div className="panel-head">
              <h2>Export details</h2>
              <div className="panel-actions">
                <button className="link" onClick={() => navigate(`/job/${job.id}`)}>View run →</button>
                <button className="link danger-link" onClick={() => setConfirmPurge(true)}>Remove files</button>
              </div>
            </div>
            <dl className="meta">
              <div><dt>Run</dt><dd>Job #{job.id}</dd></div>
              <div><dt>Schema</dt><dd>{job.schema_name ?? `schema #${job.input_schema_id}`}</dd></div>
              <div><dt>Rows</dt><dd>{job.rows_out ?? 0} exported</dd></div>
              <div><dt>Parquet</dt><dd>{job.output_dir}/output.parquet</dd></div>
            </dl>
            {confirmPurge && <div className="output-purge-confirm">
              <strong>Remove output.parquet, sample.csv, and the run workspace?</strong>
              <span>This cannot be undone. The job record and timeline will remain.</span>
              <div>
                <button className="danger-button" disabled={purging} onClick={() => void purge()}>{purging ? 'Removing…' : 'Remove generated files'}</button>
                <button className="link" disabled={purging} onClick={() => setConfirmPurge(false)}>Cancel</button>
              </div>
            </div>}
          </section>
          <section className="panel">
            <div className="panel-head">
              <h2>Sample</h2>
              <span className="panel-note">first {sample.rows.length} rows from sample.csv</span>
            </div>
            {sample.headers.length === 0 ? <p className="empty">The export sample was empty.</p> : (
              <div className="sample-table-wrap">
                <table className="sample-table">
                  <thead><tr>{sample.headers.map((header) => <th key={header}>{header}</th>)}</tr></thead>
                  <tbody>{sample.rows.map((row, rowIndex) => <tr key={rowIndex}>{sample.headers.map((header, columnIndex) => <td key={`${rowIndex}-${header}`}>{row[columnIndex] ?? ''}</td>)}</tr>)}</tbody>
                </table>
              </div>
            )}
          </section>
        </>}
      </main>
    </AppShell>
  );
}
