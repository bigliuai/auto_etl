// Toast shapes that more than one page raises.
//
// The failure toast was written out twenty times — the same tone, the same detail
// extraction, the same `sticky` — and the one part that ever differed was the title.
// Sticky is not decoration: an error names something you have not dealt with yet, and
// it must not fade while you are reading it (see Toaster).

import type { ApiError, ToastInput } from './types';

/** Whatever the server said went wrong, or a fallback if it said nothing legible. */
export function detailOf(err: unknown): string {
  const detail = (err as ApiError)?.detail;
  return typeof detail === 'string' && detail.trim() ? detail : 'Something went wrong';
}

/** `pushToast(errorToast('Save failed', err))`. */
export function errorToast(title: string, err: unknown): ToastInput {
  return { tone: 'error', title, lines: [detailOf(err)], sticky: true };
}
