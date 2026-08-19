// Route: /register — registering signs you straight in, no second round-trip.

import { useNavigate } from 'react-router-dom';
import { AuthCard } from '../components/auth/AuthCard';
import { auth } from '../lib/api';
import { useStore } from '../store';

export default function Register() {
  const setUser = useStore((s) => s.setUser);
  const navigate = useNavigate();

  return (
    <AuthCard
      title="Create account"
      submitLabel="Create account"
      withDisplayName
      footer={{ prompt: 'Already have one?', linkText: 'Sign in', to: '/login' }}
      onSubmit={async ({ email, password, displayName }) => {
        setUser(await auth.register(email, password, displayName));
        navigate('/', { replace: true });
      }}
    />
  );
}
