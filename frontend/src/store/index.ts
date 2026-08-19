// Zustand store: feedCards[], activeJob, activeSchema. Everything else is per-route fetch (§2).
//
// `authReady` exists so the router can tell "not signed in" from "haven't asked yet" —
// without it every reload flashes the login page before /auth/me answers.

import { create } from 'zustand';
import { auth } from '../lib/api';
import type { User } from '../lib/types';

interface AppState {
  user: User | null;
  authReady: boolean;
  setUser: (user: User | null) => void;
  loadSession: () => Promise<void>;
  signOut: () => Promise<void>;
}

export const useStore = create<AppState>((set) => ({
  user: null,
  authReady: false,

  setUser: (user) => set({ user, authReady: true }),

  loadSession: async () => {
    try {
      set({ user: await auth.me(), authReady: true });
    } catch {
      set({ user: null, authReady: true });
    }
  },

  signOut: async () => {
    await auth.logout().catch(() => undefined); // already-expired cookie: still sign out locally
    set({ user: null });
  },
}));
