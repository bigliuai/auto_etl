# fix_issue.v1

Context: issue key, error excerpt, current metadata/mapping, <=5 offending output
values, the raw input values behind them, sample rows.
Output: {target_type, target_id, new_value, rationale}.

Versioned by filename — the version string is recorded in
`ai_interventions.evidence_json.prompt_template`, so a bad fix at the venue is
traceable to the exact prompt that produced it.
