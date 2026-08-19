// Route: /login

import { useNavigate, useLocation } from 'react-router-dom';
import { AuthCard } from '../components/auth/AuthCard';
import { auth } from '../lib/api';
import { useStore } from '../store';

export default function Login() {
  const setUser = useStore((s) => s.setUser);
  const navigate = useNavigate();
  const location = useLocation();

  // RequireAuth stashes where the user was headed; send them back there.
  const from = (location.state as { from?: string } | null)?.from ?? '/';

  return (
    <AuthCard
      title="Sign in"
      submitLabel="Sign in"
      footer={{ prompt: 'No account?', linkText: 'Create one', to: '/register' }}
      onSubmit={async ({ email, password }) => {
        setUser(await auth.login(email, password));
        navigate(from, { replace: true });
      }}
    />
  );
}
