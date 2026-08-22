// Shared types generated from / mirrored against backend/app/models (enum catalogue §3.14).

export interface User {
  id: number;
  email: string;
  display_name: string;
  company_domain: string;
  created_at: string;
  last_login_at: string | null;
}

export interface ApiError {
  status: number;
  detail: string;
}

// ---------------------------------------------------------------- intake (§3.5, §4)

/** The §3.5 sniff: eight keys, all deterministic, no LLM involved. */
export interface Fingerprint {
  ext: string;
  delimiter: string | null;
  ncols: number | null;
  has_header: boolean;
  row_width: number | null;
  encoding: string | null;
  header_hash: string | null;
  first_row_len: number | null;
}

export type InboxFileStatus =
  | 'received'
  | 'fingerprinted'
  | 'matched'
  | 'drafting'
  | 'needs_review'
  | 'duplicate'
  | 'rejected';

export interface InboxFile {
  id: number;
  path: string;
  original_filename: string;
  content_hash: string;
  size_bytes: number;
  received_at: string;
  status: InboxFileStatus;
  sample_path: string | null;
  fingerprint: Fingerprint | null;
  /** How the file got identified (§3.5). 'none' = nothing claimed it. */
  match_method: 'pattern+structure' | 'agent' | 'human' | 'none' | null;
  /** Null for a deterministic match — a regex either matched or it did not. */
  match_confidence: number | null;
  input_schema_id: number | null;
  /** What this filename generalises to, offered when attaching the file to a schema by
   *  hand. Derived server-side so the dialog and the drafting path agree on the rule. */
  suggested_filename_pattern: string | null;
  /** The matcher's structural factor. Equal values mean a schema can read this file —
   *  the hash covers the delimiter and format, not just the column names. */
  structure_fingerprint: string | null;
  /** "pipe-delimited, 42 cols" — what this file is, in one phrase. Composed by the
   *  server's `fingerprint.describe`, which also writes the feed card's, so a file
   *  cannot describe itself one way here and another way in the activity feed. */
  format_summary: string | null;
}

export interface AddResult {
  source_path: string;
  scanned: number;
  added: InboxFile[];
  duplicates: { path: string; existing_file_id: number }[];
  rejected: { path: string; file_id: number | null; reason: string }[];
}

// ---------------------------------------------------------------- browsing

export interface DirEntry {
  name: string;
  path: string;
}

export interface FileEntry {
  name: string;
  path: string;
  size_bytes: number;
  modified_at: string;
}

/** `parent: null` means this is an ingest root — there is no way further up. */
export interface DirListing {
  path: string;
  parent: string | null;
  roots: string[];
  dirs: DirEntry[];
  files: FileEntry[];
}

// ---------------------------------------------------------------- feed (§3.4)

export interface FeedEvent {
  id: number;
  ts: string;
  actor: 'user' | 'agent' | 'system';
  actor_user_id: number | null;
  actor_detail: string | null;
  verb: string;
  object_type: string;
  object_id: number | null;
  /** Pre-rendered at insert (§3.4). The frontend never formats this. */
  summary: string;
  detail: Record<string, unknown> | null;
}

export interface FeedPage {
  events: FeedEvent[];
  next_before_id: number | null;
}

// ---------------------------------------------------------------- toasts

export type ToastTone = 'success' | 'warn' | 'error';

export interface ToastInput {
  tone: ToastTone;
  title: string;
  /** Secondary lines: counts, reasons, whatever the title does not fit. */
  lines?: string[];
  /** Errors stay until dismissed; everything else fades. */
  sticky?: boolean;
}

export interface Toast extends ToastInput {
  id: number;
}

// ------------------------------------------------------- schemas (§3.6–§3.10)

export type SchemaStatus = 'draft' | 'committed' | 'archived';
export type FileFormat = 'csv' | 'parquet' | 'fixed';
export type Confidence = 'high' | 'med' | 'low';

export interface MasterField {
  id: number;
  ord: number;
  name: string;
  description: string | null;
  dtype: string;
  regex: string | null;
  required: boolean;
  example_value: string | null;
}

export interface MasterSchema {
  id: number;
  name: string;
  description: string | null;
  status: SchemaStatus;
  created_at: string;
  committed_at: string | null;
  fields: MasterField[];
  /** Input schemas targeting this master. Non-zero ⇒ genuinely frozen: the
   *  revert-to-draft path is refused while anything maps into this shape. */
  dependent_input_schemas: number;
}

export interface InputField {
  id: number;
  ord: number;
  name: string;
  dtype_guess: string;
  width: number | null;
  sample_values: string[];
  confidence: Confidence | null;
}

export interface InputFieldInput {
  id: number;
  name: string;
  dtype_guess: string;
  width: number | null;
}

/** One row of the Studio grid. `id` is null while no mapping row exists yet. */
export interface Mapping {
  id: number | null;
  master_field_id: number;
  master_field_name: string;
  required: boolean;
  expression_sql: string | null;
  confidence: Confidence | null;
  source: 'agent' | 'user';
  syntax_ok: boolean | null;
  last_edited_at: string | null;
}

/** The three positions of the autonomy dial (§2.4, §3.14). */
export type AutonomyMode = 'manual' | 'review' | 'auto';

/** The global dial (§3.3). One row, so there is no id and no list.
 *
 *  `retry_budget` is the stored number, not the effective one: nothing spends it under
 *  manual or review, but the stepper has to remember where it was for the next time
 *  the dial points at autopilot. */
export interface Settings {
  autonomy: AutonomyMode;
  retry_budget: number;
  label: string;
  updated_at: string;
  updated_by: number | null;
}

export interface InputSchema {
  id: number;
  system_name: string | null;
  master_schema_name: string | null;
  vendor: string;
  /** Empty on a draft that has not been assigned an output master yet. */
  master_schema_id: number | null;
  version: number;
  /** What `version` becomes at commit. A draft carries the stored DEFAULT 1 until then,
   *  so the name preview reads this instead and shows the name commit will assign. */
  projected_version: number;
  /** The whole name commit would assign, composed by the server from the same function
   *  commit calls. Null until an output master is chosen. Read it rather than rebuilding
   *  it here: the local copy omitted the delimiter token and was wrong for every feed
   *  that was not comma-delimited. */
  projected_system_name: string | null;
  status: SchemaStatus;
  file_format: FileFormat;
  delimiter: string | null;
  quote_char: string | null;
  has_header: boolean;
  skip_rows: number;
  encoding: string;
  row_width: number | null;
  ncols: number | null;
  structure_fingerprint: string | null;
  /** Every naming rule this schema claims files by. A list because one feed outlives
   *  one naming convention — a vendor switching date formats has not become a new feed. */
  filename_patterns: string[];
  precondition_sql: string | null;
  autonomy_override: string | null;
  source_file_id: number | null;
  created_at: string;
  committed_at: string | null;
  fields: InputField[];
  mappings: Mapping[];
}

/** Why commit is refused (§3.10). `[]` means the button is live. */
export interface BlockingField {
  master_field_id: number;
  name: string;
  reason: string;
}

export interface GateResult {
  can_commit: boolean;
  blocking: BlockingField[];
}

export interface CheckResult {
  ok: boolean;
  error: string | null;
  /** Row-1 evaluation, when the schema has a sample file to run against. */
  preview: string | null;
}

/** A master field on the way in. `id` identifies an existing field so the server can
 *  edit it in place — mappings point at these ids, so replacing them would orphan
 *  every expression. Absent ⇒ a new field. `ord` is the list position (§3.7). */
export interface MasterFieldInput {
  id?: number | null;
  name: string;
  description?: string | null;
  dtype: string;
  regex?: string | null;
  required: boolean;
  example_value?: string | null;
}

/** One timeline row (§3.12). `message` is composed server-side and printed verbatim —
 *  the live view and the reload view are the same rows, so they must read identically. */
export interface JobEvent {
  id: number;
  seq: number;
  ts: string;
  kind: 'step_start' | 'step_ok' | 'error' | 'ai_proposal' | 'ai_fix' | 'human_fix'
      | 'pause' | 'resume' | 'interrupt' | 'export' | 'info';
  step: 'import' | 'precondition' | 'map' | 'validate' | 'export' | null;
  field_name: string | null;
  message: string;
  payload: Record<string, unknown> | null;
}

export type JobStatus =
  | 'scheduled' | 'queued' | 'running' | 'paused'
  | 'interrupted' | 'finished' | 'failed' | 'cancelled';

/** The mapping logic and target rule in force when an interrupted run stopped. */
export interface JobMappingContext {
  field_name: string;
  committed_expression_sql: string | null;
  effective_expression_sql: string | null;
  dtype: string;
  required: boolean;
  regex: string | null;
}

/** One execution attempt (§3.11). The three row counters are separate because
 *  "where did my rows go" is answered by the one in the middle. */
export interface Job {
  id: number;
  input_schema_id: number;
  schema_name: string | null;
  inbox_file_id: number | null;
  parent_job_id: number | null;
  input_path: string;
  filename: string;
  output_dir: string;
  status: JobStatus;
  current_step: string | null;
  current_field: string | null;
  autonomy_mode: string;
  retry_budget: number;
  /** The frozen policy as §2.4 names it. Composed server-side — a mode is not a
   *  sentence on its own, since the budget is half of what `auto` means. */
  autonomy_label: string;
  rows_in: number | null;
  rows_kept: number | null;
  rows_out: number | null;
  error_summary: string | null;
  started_at: string | null;
  finished_at: string | null;
  /** Non-null means the job record remains, but its generated files were removed. */
  output_purged_at: string | null;
  created_at: string;
  mapping_fix: JobMappingContext | null;
  events: JobEvent[];
}

/** The bounded, browser-readable preview written with each finished parquet export. */
export interface JobSample {
  headers: string[];
  rows: string[][];
}
