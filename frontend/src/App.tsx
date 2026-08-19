// App shell: router, WS connection, global header strip
//
// Only auth is wired today. Inbox / Schema Studio / Job Timeline mount here as they land.

import { useEffect, type ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import Login from './routes/Login';
import Register from './routes/Register';
import { useStore } from './store';

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, authReady } = useStore();
  const location = useLocation();

  // Until /auth/me answers we know nothing — rendering the login page here would
  // flash it on every reload for an already-signed-in user.
  if (!authReady) return <div className="boot" />;
  if (!user) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <>{children}</>;
}

function Placeholder() {
  const { user, signOut } = useStore();
  return (
    <div className="shell">
      <header className="header-strip">
        <span className="brand">AutoETL</span>
        <span className="user-chip" title={user?.email}>
          {user?.display_name}
          <em>{user?.company_domain}</em>
        </span>
        <button className="link" onClick={signOut}>Sign out</button>
      </header>
      <main className="stage">
        <p>Signed in. The Inbox lands here next — drop zone, activity feed, stat chips (§2.1).</p>
      </main>
    </div>
  );
}

export default function App() {
  const { authReady, user, loadSession } = useStore();

  useEffect(() => {
    void loadSession();
  }, [loadSession]);

  return (
    <BrowserRouter>
      <Routes>
        {/* Already signed in? /login and /register are pointless — bounce home. */}
        <Route
          path="/login"
          element={authReady && user ? <Navigate to="/" replace /> : <Login />}
        />
        <Route
          path="/register"
          element={authReady && user ? <Navigate to="/" replace /> : <Register />}
        />
        <Route path="/" element={<RequireAuth><Placeholder /></RequireAuth>} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
