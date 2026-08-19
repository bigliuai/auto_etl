// Zustand store: feedCards[], activeJob, activeSchema. Everything else is per-route fetch (§2).
//
// `authReady` exists so the router can tell "not signed in" from "haven't asked yet" —
// without it every reload flashes the login page before /auth/me answers.
//
// The feed lives here rather than in the Inbox route because §2.1's cards arrive two
// ways: fetched on load, and pushed over the WS as jobs run. `prependEvents` is the
// seam the socket will call, so adding it later changes no component.

import { create } from 'zustand';
import { auth, feed } from '../lib/api';
import type { FeedEvent, Toast, ToastInput, User } from '../lib/types';

let nextToastId = 1;

interface AppState {
  user: User | null;
  authReady: boolean;
  setUser: (user: User | null) => void;
  loadSession: () => Promise<void>;
  signOut: () => Promise<void>;

  toasts: Toast[];
  pushToast: (toast: ToastInput) => void;
  dismissToast: (id: number) => void;

  feedEvents: FeedEvent[];
  feedCursor: number | null;
  feedLoading: boolean;
  loadFeed: () => Promise<void>;
  loadMoreFeed: () => Promise<void>;
  prependEvents: (events: FeedEvent[]) => void;
}

export const useStore = create<AppState>((set, get) => ({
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
    set({ user: null, feedEvents: [], feedCursor: null, toasts: [] });
  },

  // Toasts (§2.1). Ids are minted from a counter rather than derived from array
  // position, so dismissing one mid-stack cannot shift another's identity out from
  // under its auto-dismiss timer.
  toasts: [],

  pushToast: (toast) => set({ toasts: [...get().toasts, { ...toast, id: nextToastId++ }] }),

  dismissToast: (id) => set({ toasts: get().toasts.filter((t) => t.id !== id) }),

  feedEvents: [],
  feedCursor: null,
  feedLoading: false,

  loadFeed: async () => {
    set({ feedLoading: true });
    try {
      const page = await feed.list();
      set({ feedEvents: page.events, feedCursor: page.next_before_id });
    } finally {
      set({ feedLoading: false });
    }
  },

  loadMoreFeed: async () => {
    const cursor = get().feedCursor;
    if (cursor === null || get().feedLoading) return;
    set({ feedLoading: true });
    try {
      const page = await feed.list(50, cursor);
      set({
        feedEvents: [...get().feedEvents, ...page.events],
        feedCursor: page.next_before_id,
      });
    } finally {
      set({ feedLoading: false });
    }
  },

  // Newest first, and de-duped by id: a WS push can race the fetch that already
  // included the same row.
  prependEvents: (events) => {
    const known = new Set(get().feedEvents.map((e) => e.id));
    const fresh = events.filter((e) => !known.has(e.id));
    if (fresh.length) set({ feedEvents: [...fresh, ...get().feedEvents] });
  },
}));
