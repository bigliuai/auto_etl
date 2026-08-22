// REST client for /api — one function per endpoint in §4.
//
// Same-origin in dev via the vite proxy, so `credentials: 'include'` is belt-and-braces
// rather than load-bearing — it matters the moment the SPA is served from anywhere else.

import type { AddResult, ApiError, AutonomyMode, CheckResult, Confidence, DirListing, FeedPage, GateResult, InboxFile, InputFieldInput, InputSchema, Job, JobSample, MasterFieldInput, MasterSchema, SchemaStatus, Settings, User } from './types';

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(`/api${path}`, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });

  if (res.status === 204) return undefined as T;

  const body = await res.json().catch(() => null);
  if (!res.ok) {
    // FastAPI validation errors arrive as {detail: [{msg, loc}, ...]}; flatten to a
    // sentence so a form can render one line instead of introspecting the shape.
    const detail = body?.detail;
    const message = Array.isArray(detail)
      ? detail.map((d: { msg?: string }) => d.msg ?? 'invalid value').join('; ')
      : typeof detail === 'string'
        ? detail
        : `request failed (${res.status})`;
    throw { status: res.status, detail: message } satisfies ApiError;
  }
  return body as T;
}

export const auth = {
  register: (email: string, password: string, display_name: string) =>
    request<User>('/auth/register', {
      method: 'POST',
      body: JSON.stringify({ email, password, display_name }),
    }),

  login: (email: string, password: string) =>
    request<User>('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password }),
    }),

  logout: () => request<void>('/auth/logout', { method: 'POST' }),

  // 401 is the normal signed-out answer, not a failure worth throwing over.
  me: async (): Promise<User | null> => {
    try {
      return await request<User>('/auth/me');
    } catch (err) {
      if ((err as ApiError).status === 401) return null;
      throw err;
    }
  },
};

export const fs = {
  /** Browse the server's own filesystem. The browser can never hand us a real path,
   *  so this is where the picker's paths come from (§4). */
  list: (path?: string) =>
    request<DirListing>(`/fs/list${path ? `?path=${encodeURIComponent(path)}` : ''}`),
};

export const inbox = {
  /** Register a file, or every file in a folder, in place. Re-adding is a no-op:
   *  `duplicates` carries what was already known. */
  add: (path: string, recursive = false) =>
    request<AddResult>('/inbox/add', {
      method: 'POST',
      body: JSON.stringify({ path, recursive }),
    }),

  files: (limit = 50) => request<InboxFile[]>(`/inbox/files?limit=${limit}`),

  /** Removes the inbox record and generated sample, never the original source file. */
  delete: (file_id: number) => request<void>(`/inbox/files/${file_id}`, { method: 'DELETE' }),

  /** Claim a file for a committed schema by hand, optionally teaching that schema the
   *  naming rule that would have claimed it. Returns the schema, whose pattern list is
   *  the part that changed. */
  attach: (file_id: number, input_schema_id: number, add_pattern: string | null = null) =>
    request<InputSchema>(`/inbox/files/${file_id}/attach`, {
      method: 'POST',
      body: JSON.stringify({ input_schema_id, add_pattern }),
    }),
};

export const feed = {
  list: (limit = 50, beforeId?: number) =>
    request<FeedPage>(
      `/feed?limit=${limit}${beforeId ? `&before_id=${beforeId}` : ''}`,
    ),
};

export const schemas = {
  masters: (status?: SchemaStatus) =>
    request<MasterSchema[]>(`/schemas/master${status ? `?status=${status}` : ''}`),

  master: (id: number) => request<MasterSchema>(`/schemas/master/${id}`),

  createMaster: (body: { name: string; description?: string | null; fields: MasterFieldInput[] }) =>
    request<MasterSchema>('/schemas/master', { method: 'POST', body: JSON.stringify(body) }),

  /** `fields`, when present, replaces the whole list — the server renumbers `ord`. */
  patchMaster: (id: number, patch: { name?: string; description?: string | null; fields?: MasterFieldInput[] }) =>
    request<MasterSchema>(`/schemas/master/${id}`, { method: 'PATCH', body: JSON.stringify(patch) }),

  commitMaster: (id: number) =>
    request<MasterSchema>(`/schemas/master/${id}/commit`, { method: 'POST' }),

  /** Back to draft so it can be corrected. Refused while any input schema maps into
   *  it — saving an edit does this implicitly. */
  uncommitMaster: (id: number) =>
    request<MasterSchema>(`/schemas/master/${id}/uncommit`, { method: 'POST' }),

  /** Drafts only — the server answers 409 for anything committed. */
  deleteMaster: (id: number) => request<void>(`/schemas/master/${id}`, { method: 'DELETE' }),

  deleteInput: (id: number) => request<void>(`/schemas/input/${id}`, { method: 'DELETE' }),

  /** List view: fields and mappings are omitted server-side, so this stays cheap. */
  inputs: (status?: SchemaStatus) =>
    request<InputSchema[]>(`/schemas/input${status ? `?status=${status}` : ''}`),

  input: (id: number) => request<InputSchema>(`/schemas/input/${id}`),

  /** Deterministic drafting — every parse setting comes from the file's fingerprint. */
  fromFile: (file_id: number, vendor: string, master_schema_id: number | null) =>
    request<InputSchema>('/schemas/input/from-file', {
      method: 'POST',
      body: JSON.stringify({ file_id, vendor, master_schema_id }),
    }),

  patchInput: (id: number, patch: Partial<Pick<InputSchema,
    'vendor' | 'file_format' | 'delimiter' | 'quote_char' | 'has_header' | 'skip_rows' |
    'encoding' | 'row_width' | 'ncols' | 'filename_patterns' | 'precondition_sql' |
    'autonomy_override' | 'master_schema_id'>> & { fields?: InputFieldInput[] }) =>
    request<InputSchema>(`/schemas/input/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),

  /** Returns the whole schema: saving a mapping changes the gate, and the commit
   *  button reads it. */
  setMapping: (
    id: number,
    masterFieldId: number,
    body: { expression_sql?: string | null; confidence?: Confidence },
  ) =>
    request<InputSchema>(`/schemas/input/${id}/mappings/${masterFieldId}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),

  gate: (id: number) => request<GateResult>(`/schemas/input/${id}/gate`),

  commitInput: (id: number) =>
    request<InputSchema>(`/schemas/input/${id}/commit`, { method: 'POST' }),

  /** Syntax check + row-1 preview. Stores nothing — safe to call while typing. */
  check: (input_schema_id: number, expression: string, kind: 'mapping' | 'precondition' = 'mapping') =>
    request<CheckResult>('/mappings/check', {
      method: 'POST',
      body: JSON.stringify({ expression, input_schema_id, kind }),
    }),
};


/** Jobs (§3.11, §4). A run happens on the server's own thread, so `create` returns a
 *  queued row and the caller watches it move; there is no long-held request to lose. */
export const jobs = {
  list: (limit = 50) => request<Job[]>(`/jobs?limit=${limit}`),

  /** Job plus its whole timeline — what the open card polls while a run is in flight. */
  get: (id: number) => request<Job>(`/jobs/${id}`),

  /** The exporter's capped CSV preview, available once a run has finished. */
  sample: (id: number) => request<JobSample>(`/jobs/${id}/sample`),

  /** Remove only the generated artifacts; the job record and timeline remain. */
  purgeOutput: (id: number) => request<void>(`/jobs/${id}/output`, { method: 'DELETE' }),

  /** The schema is optional: a matched file already carries the one that reads it. */
  run: (body: { inbox_file_id?: number; input_schema_id?: number; input_path?: string }) =>
    request<Job>('/jobs', { method: 'POST', body: JSON.stringify(body) }),

  /** Continue from the step that failed — the imported rows are still in work.duckdb. */
  resume: (id: number) => request<Job>(`/jobs/${id}/resume`, { method: 'POST' }),

  /** Store a human repair on this run only; the committed schema is left unchanged. */
  fixMapping: (id: number, body: { field_name: string; expression_sql: string }) =>
    request<Job>(`/jobs/${id}/mapping-fix`, { method: 'POST', body: JSON.stringify(body) }),

  /** A fresh child job with its own output dir; nothing exported is written over. */
  rerun: (id: number) => request<Job>(`/jobs/${id}/rerun`, { method: 'POST' }),
};


/** The global autonomy dial (§3.3). A singleton row, so: no id, no list, no create —
 *  the row is seeded with the database precisely so every job has a policy to fall
 *  back to, and something that cannot be absent cannot be created either. */
export const settings = {
  get: () => request<Settings>('/settings'),

  /** Partial: the half left out stays where it was. */
  patch: (patch: { autonomy?: AutonomyMode; retry_budget?: number }) =>
    request<Settings>('/settings', { method: 'PATCH', body: JSON.stringify(patch) }),
};
