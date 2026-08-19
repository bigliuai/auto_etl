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
