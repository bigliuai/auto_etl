// Route: /output — stage 4. What each run produced.
//
// A run writes data/runs/<job_id>/output.parquet plus a 100-row sample.csv (§1, §3.11),
// and this is where they are browsable without a terminal. Nothing to list until the
// engine exists, so the page explains the contract instead of pretending to be empty.

import { AppShell, PageHead, STAGES } from '../components/common/AppShell';

export default function Output() {
  return (
    <AppShell>
      <main className="page">
        <PageHead title="Output" blurb={STAGES[3].blurb} />

        <section className="panel">
          <div className="panel-head">
            <h2>Exports</h2>
            <span className="panel-note">newest first, once runs exist</span>
          </div>
          <p className="empty">No runs have exported anything yet.</p>
        </section>

        <section className="panel">
          <div className="panel-head">
            <h2>What lands here</h2>
            <span className="panel-note">per run, under data/runs/&lt;job_id&gt;/</span>
          </div>
          <dl className="meta">
            <div>
              <dt>output.parquet</dt>
              <dd>The mapped, validated rows — one column per master field, in <code>ord</code> order.</dd>
            </div>
            <div>
              <dt>sample.csv</dt>
              <dd>The first 100 rows, which is what this page will preview inline.</dd>
            </div>
            <div>
              <dt>work.duckdb</dt>
              <dd>The run's scratch database. Business rows never enter app.db (§3.0).</dd>
            </div>
            <div>
              <dt>run.log</dt>
              <dd>Everything the engine printed, alongside the timeline's own events.</dd>
            </div>
          </dl>
        </section>
      </main>
    </AppShell>
  );
}
