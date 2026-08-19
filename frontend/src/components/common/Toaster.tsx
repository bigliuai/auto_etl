// Transient notifications (§2.1). Mounted once in the app shell; anything can raise one
// with `useStore().pushToast(...)`.
//
// Errors are sticky and everything else fades, because the two have different jobs: a
// success toast confirms something you just watched happen, an error names something
// you have not dealt with yet and must not vanish while you read it.

import { useEffect } from 'react';
import { useStore } from '../../store';
import type { Toast } from '../../lib/types';

const DISMISS_MS = 6000;

const GLYPH: Record<Toast['tone'], string> = {
  success: '✓',
  warn: '!',
  error: '✕',
};

function ToastRow({ toast }: { toast: Toast }) {
  const dismiss = useStore((s) => s.dismissToast);

  useEffect(() => {
    if (toast.sticky) return;
    const timer = window.setTimeout(() => dismiss(toast.id), DISMISS_MS);
    return () => window.clearTimeout(timer);
  }, [toast.id, toast.sticky, dismiss]);

  return (
    <div className={`toast toast-${toast.tone}`} role="status">
      <span className="toast-glyph" aria-hidden>
        {GLYPH[toast.tone]}
      </span>
      <div className="toast-body">
        <p className="toast-title">{toast.title}</p>
        {toast.lines?.map((line, i) => (
          <p key={i} className="toast-line">
            {line}
          </p>
        ))}
      </div>
      <button className="toast-close" onClick={() => dismiss(toast.id)} aria-label="Dismiss">
        ×
      </button>
    </div>
  );
}

export function Toaster() {
  const toasts = useStore((s) => s.toasts);
  if (!toasts.length) return null;

  return (
    <div className="toaster" aria-live="polite">
      {toasts.map((t) => (
        <ToastRow key={t.id} toast={t} />
      ))}
    </div>
  );
}

export default Toaster;
