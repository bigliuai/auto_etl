// Shared shell for /login and /register — same layout, different copy and submit.

import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import type { ApiError } from '../../lib/types';

export interface AuthCardProps {
  title: string;
  submitLabel: string;
  withDisplayName?: boolean;
  footer: { prompt: string; linkText: string; to: string };
  onSubmit: (fields: { email: string; password: string; displayName: string }) => Promise<void>;
}

export function AuthCard({ title, submitLabel, withDisplayName, footer, onSubmit }: AuthCardProps) {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      await onSubmit({ email, password, displayName });
    } catch (err) {
      setError((err as ApiError).detail ?? 'Something went wrong');
      setBusy(false); // stay mounted on failure; success navigates away
    }
  }

  return (
    <div className="auth-page">
      <form className="auth-card" onSubmit={handleSubmit}>
        <div className="auth-brand">AutoETL</div>
        <h1>{title}</h1>

        {withDisplayName && (
          <label>
            Name
            <input
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              autoComplete="name"
              required
              autoFocus
              placeholder="Sajil Awale"
            />
          </label>
        )}

        <label>
          Email
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoComplete="username"
            required
            autoFocus={!withDisplayName}
            placeholder="you@company.com"
          />
        </label>

        <label>
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={withDisplayName ? 'new-password' : 'current-password'}
            required
          />
        </label>

        {error && <p className="auth-error" role="alert">{error}</p>}

        <button type="submit" disabled={busy}>
          {busy ? 'Working…' : submitLabel}
        </button>

        <p className="auth-footer">
          {footer.prompt} <Link to={footer.to}>{footer.linkText}</Link>
        </p>
      </form>
    </div>
  );
}
