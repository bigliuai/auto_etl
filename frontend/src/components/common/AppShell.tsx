// The frame every signed-in page renders inside: brand, stage nav, user chip.
//
// The nav is the pipeline, in order — Ingest → Schemas → Jobs → Output. That ordering
// is the product's explanation of itself: someone who has never seen this can read the
// bar left to right and know what happens to a file. Which is also why the stages that
// do not exist yet are still listed and still clickable: a nav that grows an item every
// week teaches the shape of the system twice. Their pages say what lands there instead.

import type { ReactNode } from 'react';
import { NavLink } from 'react-router-dom';
import { useStore } from '../../store';
import { AutonomyDial } from './AutonomyDial';

interface Stage {
  to: string;
  label: string;
  /** The one-line "what happens here", shown under the page title. */
  blurb: string;
}

export const STAGES: Stage[] = [
  { to: '/', label: 'Ingest', blurb: 'Point at a file or folder. Nothing is copied.' },
  { to: '/schemas', label: 'Schemas', blurb: 'How a vendor file is read, and what it becomes.' },
  { to: '/jobs', label: 'Jobs', blurb: 'Import → precondition → map → validate → export.' },
  { to: '/output', label: 'Output', blurb: 'The clean, validated data each run produced.' },
];

export function AppShell({ children }: { children: ReactNode }) {
  const { user, signOut } = useStore();

  return (
    <div className="shell">
      <header className="nav-bar">
        <span className="brand">AutoETL</span>

        <nav className="nav-stages">
          {STAGES.map((stage, i) => (
            <span className="nav-stage" key={stage.to}>
              <NavLink
                to={stage.to}
                // `end` only on "/" — without it the index route stays active on
                // every child path and two tabs light up at once.
                end={stage.to === '/'}
                className={({ isActive }) => (isActive ? 'nav-link is-active' : 'nav-link')}
              >
                {stage.label}
              </NavLink>
              {i < STAGES.length - 1 && <span className="nav-arrow">→</span>}
            </span>
          ))}
        </nav>

        <AutonomyDial />

        <span className="user-chip" title={user?.email}>
          {user?.display_name}
          <em>{user?.company_domain}</em>
        </span>
        <button className="link" onClick={() => void signOut()}>
          Sign out
        </button>
      </header>

      {children}
    </div>
  );
}

/** Page title + the stage's own one-liner, so each page says what it is for. */
export function PageHead({
  title,
  blurb,
  children,
}: {
  title: string;
  blurb?: string;
  children?: ReactNode;
}) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {blurb && <p>{blurb}</p>}
      </div>
      {children && <div className="page-head-actions">{children}</div>}
    </div>
  );
}

export default AppShell;
