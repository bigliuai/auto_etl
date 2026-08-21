"""Hand-written SQL the services call. Notably the ones the design pins down:

- feed page:        events ORDER BY ts DESC (ix_events_ts)
- commit gate:      required master fields with no valid mapping (§3.10)
- budget consumed:  COUNT(*) FROM ai_interventions WHERE job_id=? AND issue_key=?
                    AND outcome='failed'  (§3.13 — the durable ledger)
- match candidates: committed input_schemas by (filename patterns, structure_fingerprint)

They live here rather than inline because each one encodes a rule from §3 that the
prose states once. A gate that drifts from its specification is a gate that passes
something it should not, and reading these four together is how you check it has not.
"""

from __future__ import annotations

# §3.10's gate, stated as its own inverse: the required fields of the target master
# that are *not* satisfied. Commit is allowed iff this returns nothing.
#
# A LEFT JOIN, not a NOT IN: a mapping row usually exists and is simply empty, and the
# three failing shapes — no row, an unchecked or broken expression, an explicit blank —
# have to be told apart to explain the refusal.
COMMIT_GATE_BLOCKING = """
SELECT mf.id   AS master_field_id,
       mf.name AS name,
       CASE
         WHEN m.id IS NULL                 THEN 'no mapping'
         WHEN m.expression_sql IS NULL     THEN 'unmapped'
         WHEN m.syntax_ok IS NULL          THEN 'never syntax-checked'
         WHEN m.syntax_ok = 0              THEN 'expression does not compile'
         ELSE 'unmapped'
       END AS reason
  FROM master_fields mf
  LEFT JOIN mappings m
   ON m.master_field_id = mf.id
   AND m.input_schema_id = :input_schema_id
 WHERE mf.master_schema_id = :master_schema_id
   AND mf.required = 1
   AND NOT (m.expression_sql IS NOT NULL AND m.syntax_ok = 1)
 ORDER BY mf.ord
"""


# The matcher's candidate scan (§3.8). Deliberately unfiltered beyond `committed`:
# the remaining factors are a regex test and two equality checks that SQL would have
# to do with LIKE and guesswork. ix_input_schemas_live covers this.
MATCH_CANDIDATES = """
SELECT * FROM input_schemas
 WHERE status = 'committed'
   AND filename_patterns_json IS NOT NULL
 ORDER BY id
"""


# The versioning rule's lookup (§3.8). Archived rows are included on purpose: they
# still hold their version numbers, and the 4-column UNIQUE spans every status — so
# ignoring them would re-mint a v1 that already exists and fail at INSERT.
VERSION_PEAK = """
SELECT MAX(version) AS peak FROM input_schemas
 WHERE vendor = ?
   AND master_schema_id = ?
   AND structure_fingerprint IS ?
   AND status IN ('committed','archived')
"""


# The previous holder of a lineage, demoted on commit of its successor. Only one row
# can be `committed` at a time; that invariant is what makes the matcher's "exactly
# one match" test meaningful rather than a coin flip between versions.
ARCHIVE_PREVIOUS = """
UPDATE input_schemas
   SET status = 'archived'
 WHERE vendor = ?
   AND master_schema_id = ?
   AND structure_fingerprint IS ?
   AND status = 'committed'
   AND id <> ?
"""


# The Studio grid, and the shape MappingOut.from_row expects: every master field of
# the target, with its mapping if one exists. LEFT JOIN from the fields so an
# unmapped required field is a visible empty row rather than a missing one.
MAPPINGS_FOR_SCHEMA = """
SELECT m.id, m.input_schema_id, mf.id AS master_field_id, mf.name AS master_field_name,
       mf.required,
       m.expression_sql, m.confidence, m.source, m.syntax_ok,
       m.last_edited_by, m.last_edited_at
  FROM master_fields mf
  LEFT JOIN mappings m
    ON m.master_field_id = mf.id
   AND m.input_schema_id = :input_schema_id
 WHERE mf.master_schema_id = :master_schema_id
 ORDER BY mf.ord
"""

# What the ETL engine reads to build one run: every output column of the target master,
# with the expression that fills it and the rules VALIDATE checks it against. Ordered by
# `ord` because that ordering *is* the exported column order (§3.7).
#
# LEFT JOIN from `master_fields` for the same reason the Studio grid does: a field with
# no mapping row still has to appear, as `NULL AS <field>`, or the output shape would
# change from vendor to vendor.
ENGINE_COLUMNS = """
SELECT mf.id   AS master_field_id,
       mf.name AS name,
       mf.ord  AS ord,
       mf.dtype,
       mf.regex,
       mf.required,
       m.expression_sql
  FROM master_fields mf
  LEFT JOIN mappings m
    ON m.master_field_id = mf.id
   AND m.input_schema_id = :input_schema_id
 WHERE mf.master_schema_id = :master_schema_id
 ORDER BY mf.ord
"""
