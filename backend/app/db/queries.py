"""Hand-written SQL the services call. Notably the ones the design pins down:

- feed page:        events ORDER BY ts DESC (ix_events_ts)
- commit gate:      required master fields with no valid mapping and no waiver (§3.10)
- budget consumed:  COUNT(*) FROM ai_interventions WHERE job_id=? AND issue_key=?
                    AND outcome='failed'  (§3.13 — the durable ledger)
- watcher scan:     committed input_schemas by (filename_pattern, structure_fingerprint)
"""
