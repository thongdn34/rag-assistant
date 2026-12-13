"use client";

import { useQueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from "react";
import { toast } from "sonner";

import { demoLogin, getMe, ssoLogout } from "@/lib/api/endpoints";
import { SSO } from "@/lib/env";

import { sessionStore, type Session } from "./store";

type AuthContextValue = {
  /** `false` until the client knows who is signed in: localStorage (demo) or `GET /me` (SSO). */
  ready: boolean;
  session: Session | null;
  login: (username: string, password?: string) => Promise<Session>;
  logout: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

const noopSubscribe = () => () => {};

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const hydrated = useSyncExternalStore(
    noopSubscribe,
    () => true,
    () => false,
  );
  const [asked, setAsked] = useState(!SSO);
  const ready = hydrated && asked;
  const session = useSyncExternalStore(sessionStore.subscribe, sessionStore.get, () => null);

  useEffect(() => {
    if (!SSO) return;
    let stale = false;
    // Only the server knows whether the cookie is still a session; without an answer the login page is shown.
    getMe()
      .then((user) => {
        if (!stale) sessionStore.set({ user });
      })
      .catch(() => {})
      .finally(() => {
        if (!stale) setAsked(true);
      });
    return () => {
      stale = true;
    };
  }, []);

  const login = useCallback(
    async (username: string, password?: string) => {
      const result = await demoLogin(username, password);
      queryClient.clear();
      sessionStore.set(result);
      return result;
    },
    [queryClient],
  );

  const logout = useCallback(async () => {
    let providerLogout: string | null = null;
    if (SSO) {
      try {
        providerLogout = (await ssoLogout()).logout_url;
      } catch {
        // The cookie may still be a session: saying "signed out" would be untrue.
        toast.error("Chưa đăng xuất được. Vui lòng thử lại.");
        return;
      }
    }
    sessionStore.set(null);
    queryClient.clear();
    if (providerLogout) window.location.assign(providerLogout);
  }, [queryClient]);

  const value = useMemo(() => ({ ready, session, login, logout }), [ready, session, login, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}

/** The signed-in session; only call below `<RequireAuth>`. */
export function useSession(): Session {
  const { session } = useAuth();
  if (!session) throw new Error("useSession called without a session");
  return session;
}
