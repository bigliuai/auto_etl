// Route: /jobs — stage 3. One run per matched file (§3.11, §4).
//
// The page exists before the engine does, on purpose: the nav teaches the pipeline, and
// a stage that appears halfway through the build teaches it twice. What it must not do
// is imply work is happening. It says what will run here and what is ready to run.

import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AppShell, PageHead, STAGES } from '../components/common/AppShell';
import { inbox } from '../lib/api';
import type { InboxFile } from '../lib/types';

const STEPS = ['import', 'precondition', 'map', 'validate', 'export'];

export default function Jobs() {
  const navigate = useNavigate();
  const [ready, setReady] = useState<InboxFile[]>([]);

  useEffect(() => {
    void inbox.files(200).then((files) => setReady(files.filter((f) => f.status === 'matched')));
  }, []);

  return (
    <AppShell>
      <main className="page">
        <PageHead title="Jobs" blurb={STAGES[2].blurb} />

        <section className="panel">
          <div className="panel-head">
            <h2>Ready to run</h2>
            <span className="panel-note">matched files, one job each</span>
          </div>
          {ready.length === 0 ? (
            <p className="empty">
              No matched files yet. Add one on <button className="link" onClick={() => navigate('/')}>Ingest</button> —
              if a committed schema claims it, it lands here.
            </p>
          ) : (
            <ul className="row-list">
              {ready.map((file) => (
                <li key={file.id} className="row">
                  <div className="row-main">
                    <span className="row-title">{file.original_filename}</span>
                    <span className="row-sub">
                      matched by {file.match_method} · schema #{file.input_schema_id}
                    </span>
                  </div>
                  <span className="pill pill-dim">awaiting the engine</span>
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
            Each step writes a <code>job_events</code> row as it goes, and a failed step hands the
            error to the agent before retrying. The <code>jobs</code> table, the engine, and this
            page's live timeline land together in the ETL slice.
          </p>
        </section>
      </main>
    </AppShell>
  );
}
