// App shell: router, WS connection, global header strip
//
// The routes are the pipeline: / ingest → /schemas → /jobs → /output, with a detail
// route under the stage it belongs to (/schema/:id, /job/:id). Every one of them is
// mounted, including the two whose backend lands with the ETL slice — their pages say
// so rather than the nav hiding them.

import { useEffect, type ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import Inbox from './routes/Inbox';
import Jobs from './routes/Jobs';
import JobTimeline from './routes/JobTimeline';
import Output from './routes/Output';
import OutputDetail from './routes/OutputDetail';
import SchemaStudio from './routes/SchemaStudio';
import Schemas from './routes/Schemas';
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
        <Route path="/schemas" element={<RequireAuth><Schemas /></RequireAuth>} />
        <Route path="/schema/:id" element={<RequireAuth><SchemaStudio /></RequireAuth>} />
        <Route path="/jobs" element={<RequireAuth><Jobs /></RequireAuth>} />
        <Route path="/job/:id" element={<RequireAuth><JobTimeline /></RequireAuth>} />
        <Route path="/output" element={<RequireAuth><Output /></RequireAuth>} />
        <Route path="/output/:id" element={<RequireAuth><OutputDetail /></RequireAuth>} />

        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
