# Canned proposals for AUTOETL_AGENT_MODE=stub

One JSON file per (task, issue_key), replayed by the bridge on the dev machine so the
fix-it loop, the diff cards, and the budget ledger are all buildable and testable
without a GPU.

Capture real ones on the GB10 by copying out of data/proposals/ — then the stub
replays exactly what the model actually produced.

  triage.<fingerprint>.json
  draft_schema.<vendor>.json
  fix_issue.import--delimiter_mismatch.json
  fix_issue.validate-dob-regex_fail.json
