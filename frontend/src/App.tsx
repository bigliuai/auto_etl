// App shell: router, WS connection, global header strip
//
// Auth and the Inbox are wired. Schema Studio / Job Timeline mount here as they land.

import { useEffect, type ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import Inbox from './routes/Inbox';
import { Toaster } from './components/common/Toaster';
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

export default function App() {
  const { authReady, user, loadSession } = useStore();

  useEffect(() => {
    void loadSession();
  }, [loadSession]);

  return (
    <BrowserRouter>
      <Toaster />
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
        <Route path="/" element={<RequireAuth><Inbox /></RequireAuth>} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
