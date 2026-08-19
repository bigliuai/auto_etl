// REST client for /api — one function per endpoint in §4.
//
// Same-origin in dev via the vite proxy, so `credentials: 'include'` is belt-and-braces
// rather than load-bearing — it matters the moment the SPA is served from anywhere else.

import type {
  AddResult,
  ApiError,
  DirListing,
  FeedPage,
  InboxFile,
  User,
} from './types';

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
};

export const feed = {
  list: (limit = 50, beforeId?: number) =>
    request<FeedPage>(
      `/feed?limit=${limit}${beforeId ? `&before_id=${beforeId}` : ''}`,
    ),
};
