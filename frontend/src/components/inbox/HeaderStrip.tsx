// Product name, stat chips, user chip (§2.1).
//
// The autonomy dial belongs here too, but it reads default_settings — a table that
// lands with the autonomy slice. Until then the strip carries what exists.

import { useStore } from '../../store';

export function HeaderStrip({ fileCount }: { fileCount: number }) {
  const { user, signOut } = useStore();

  return (
    <header className="header-strip">
      <span className="brand">AutoETL</span>
      <span className="stat-chip">
        Files: <strong>{fileCount}</strong>
      </span>
      <span className="user-chip" title={user?.email}>
        {user?.display_name}
        <em>{user?.company_domain}</em>
      </span>
      <button className="link" onClick={() => void signOut()}>
        Sign out
      </button>
    </header>
  );
}

export default HeaderStrip;
