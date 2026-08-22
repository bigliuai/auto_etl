# Canned proposals for AUTOETL_AGENT_MODE=stub

One JSON file per (task, key), replayed by `agent/bridge.py` so callers of `bridge.run`
are buildable and testable without a model or an OpenClaw Gateway running.

Capture real ones by copying out of `data/proposals/<task>/` after a real `bridge`-mode
run — then the stub replays exactly what the model actually produced, not a hand-guess.

Naming: `<task>.<key>.json`, where `<key>` matches `bridge._proposal_key` /
`agent_tools_service._proposal_key`:

  identify.file-<file_id>.json
  map.schema-<input_schema_id>-field-<master_field_id>.json
  repair.<issue_key with ':' replaced by '_'>.json
