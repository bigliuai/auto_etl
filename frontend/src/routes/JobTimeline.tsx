// Route: /job/:id — header + live vertical event timeline (§2.3).

import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { AppShell, PageHead } from '../components/common/AppShell';
import { StatusPill } from '../components/common/StatusPill';
import { jobs } from '../lib/api';
import { errorToast } from '../lib/toast';
import { useStore } from '../store';
import type { ApiError, Job } from '../lib/types';

const ACTIVE = new Set(['queued', 'running', 'scheduled']);

/** The error that stopped this run on the field it stopped on — the newest one, since
 *  a resumed job can fail the same field twice. Read in two places (to seed the repair
 *  box, and to render the evidence panel), which is why it is a function rather than
 *  the same three lines written out twice. */
function lastFailure(job: Job | null) {
  if (!job?.current_field) return undefined;
  return [...job.events].reverse().find(
    (event) => event.kind === 'error' && event.field_name === job.current_field,
  );
}

function time(ts: string): string {
  const parsed = new Date(ts);
  return Number.isNaN(parsed.valueOf()) ? ts : parsed.toLocaleTimeString([], {
    hour: '2-digit', minute: '2-digit', second: '2-digit',
  });
}

export default function JobTimeline() {
  const { id } = useParams();
  const navigate = useNavigate();
  const pushToast = useStore((s) => s.pushToast);
  const jobId = Number(id);
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [fixExpression, setFixExpression] = useState('');
  const [savingFix, setSavingFix] = useState(false);

  const load = useCallback(async () => {
    if (!Number.isInteger(jobId) || jobId < 1) {
      setError('That job id is invalid.');
      return;
    }
    try {
      const next = await jobs.get(jobId);
      setJob(next);
      setError(null);
    } catch (err) {
      setError((err as ApiError).detail);
    }
  }, [jobId]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (!job?.current_field) return;
    const expression =
      job.mapping_fix?.effective_expression_sql ?? lastFailure(job)?.payload?.expression_sql;
    setFixExpression(typeof expression === 'string' ? expression : '');
  }, [job?.id, job?.current_field]);
  useEffect(() => {
    if (!job || !ACTIVE.has(job.status)) return undefined;
    const timer = window.setInterval(() => void load(), 1000);
    return () => window.clearInterval(timer);
  }, [job, load]);

  const rerun = async () => {
    if (!job) return;
    setBusy(true);
    try {
      const child = await jobs.rerun(job.id);
      pushToast({ tone: 'success', title: `Started rerun #${child.id}` });
      navigate(`/job/${child.id}`);
    } catch (err) {
      pushToast(errorToast('Could not rerun this job', err));
    } finally {
      setBusy(false);
    }
  };

  const resume = async () => {
    if (!job) return;
    setBusy(true);
    try {
      await jobs.resume(job.id);
      await load();
    } catch (err) {
      pushToast(errorToast('Could not resume this job', err));
    } finally {
      setBusy(false);
    }
  };

  const saveMappingFix = async () => {
    if (!job?.current_field) return;
    setSavingFix(true);
    try {
      const updated = await jobs.fixMapping(job.id, {
        field_name: job.current_field,
        expression_sql: fixExpression,
      });
      setJob(updated);
      pushToast({
        tone: 'success',
        title: `Saved a run-only fix for ${job.current_field}`,
        lines: ['The committed schema was not changed. Resume when ready.'],
      });
    } catch (err) {
      pushToast(errorToast('Could not save this mapping fix', err));
    } finally {
      setSavingFix(false);
    }
  };

  const failure = lastFailure(job);
  const offending = Array.isArray(failure?.payload?.offending)
    ? failure.payload.offending.map(String)
    : [];
  const rowsFailed = failure?.payload?.rows_failed;
  const mappingContext = job?.mapping_fix;

  return (
    <AppShell>
      <main className="page">
        <PageHead title={job ? job.filename : 'Job'} blurb="The recorded execution, step by step.">
          <button className="link" onClick={() => navigate('/jobs')}>← Jobs</button>
          {job && <StatusPill status={job.status} />}
        </PageHead>
        {error ? <p className="empty">{error}</p> : !job ? <p className="empty">Loading job…</p> : <>
          <section className="panel">
            <div className="panel-head">
              <h2>Run #{job.id}</h2>
              <div className="panel-actions">
                {job.status === 'interrupted' && <button className="primary" disabled={busy} onClick={() => void resume()}>Resume</button>}
                <button className="link" disabled={busy} onClick={() => void rerun()}>Rerun</button>
              </div>
            </div>
            <dl className="meta">
              <div><dt>Schema</dt><dd>{job.schema_name ?? `schema #${job.input_schema_id}`}</dd></div>
              <div><dt>Rows</dt><dd>{job.rows_in ?? '—'} in · {job.rows_kept ?? '—'} kept · {job.rows_out ?? '—'} out</dd></div>
              <div><dt>Output</dt><dd>{job.output_purged_at ? 'Generated files removed' : job.status === 'finished' ? <button className="link" onClick={() => navigate(`/output/${job.id}`)}>View export →</button> : 'Not exported yet'}</dd></div>
              {job.error_summary && <div><dt>Issue</dt><dd>{job.error_summary}</dd></div>}
            </dl>
          </section>
          {job.status === 'interrupted' && job.current_field && <section className="panel">
            <div className="panel-head">
              <h2>Fix mapping — {job.current_field}</h2>
              <span className="panel-note">applies to this run only</span>
            </div>
            <div className="recovery-form">
              <p>Update the expression that produced the failed field, then save it and resume the run.</p>
              {mappingContext && <div className="recovery-context">
                <div>
                  <span>Previous logic</span>
                  <code>{mappingContext.effective_expression_sql || 'No expression — this field was mapped as NULL.'}</code>
                </div>
                {mappingContext.effective_expression_sql !== mappingContext.committed_expression_sql && <div>
                  <span>Committed schema logic</span>
                  <code>{mappingContext.committed_expression_sql || 'No expression'}</code>
                </div>}
                <div>
                  <span>Expected output</span>
                  <strong>{mappingContext.dtype}{mappingContext.required ? ' · required' : ''}{mappingContext.regex ? ` · ${mappingContext.regex}` : ''}</strong>
                </div>
              </div>}
              {failure && <div className="recovery-evidence">
                <span>Failure evidence</span>
                <strong>{failure.message}</strong>
                {typeof rowsFailed === 'number' && <small>{rowsFailed} row{rowsFailed === 1 ? '' : 's'} failed</small>}
                {offending.length > 0 && <code>{offending.join(' · ')}</code>}
              </div>}
              <label>
                SQL expression
                <textarea
                  value={fixExpression}
                  onChange={(event) => setFixExpression(event.target.value)}
                  spellCheck={false}
                  placeholder="e.g. strptime(dob, '%m%d%Y')::DATE"
                />
              </label>
              <div className="recovery-actions">
                <button className="primary" disabled={savingFix || !fixExpression.trim()} onClick={() => void saveMappingFix()}>
                  {savingFix ? 'Saving…' : 'Save mapping fix'}
                </button>
                <span>Saved fixes never modify the committed schema.</span>
              </div>
            </div>
          </section>}
          <section className="panel">
            <div className="panel-head"><h2>Timeline</h2><span className="panel-note">updates while the run is active</span></div>
            {job.events.length === 0 ? <p className="empty">Waiting for the worker to begin…</p> : (
              <ol className="timeline">
                {job.events.map((event) => <li key={event.id} className={`timeline-event is-${event.kind}`}>
                  <time>{time(event.ts)}</time><span className="timeline-mark" aria-hidden>•</span>
                  <div><strong>{event.step ? `${event.step} — ` : ''}{event.message}</strong>{event.field_name && <span className="timeline-field">{event.field_name}</span>}</div>
                </li>)}
              </ol>
            )}
          </section>
        </>}
      </main>
    </AppShell>
  );
}
