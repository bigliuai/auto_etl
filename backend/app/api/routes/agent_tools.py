"""HTTP tools exposed to the sandboxed sub-agents: read_file_head, check_sql,
list_committed_schemas, write_proposal. Every call round-trips through here so it
lands in the events audit table (§5)."""
