"""Schema service — CRUD, the commit gate (§3.10), and the versioning rule (§3.8):
look up committed rows on (vendor, master_schema_id, structure_fingerprint);
bump version, archive the previous holder, generate system_name."""
