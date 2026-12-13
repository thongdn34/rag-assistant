"use client";

import { useQueryClient } from "@tanstack/react-query";
import { createContext, useCallback, useContext, useMemo, useSyncExternalStore, type ReactNode } from "react";

import { demoLogin } from "@/lib/api/endpoints";

import { sessionStore, type Session } from "./store";

type AuthContextValue = {
  /** `false` until the client has read localStorage (server render and hydration). */
  ready: boolean;
  session: Session | null;
  login: (username: string, password?: string) => Promise<Session>;
  logout: () => void;
};

const AuthContext = createContext<AuthContextValue | null>(null);

const noopSubscribe = () => () => {};

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const ready = useSyncExternalStore(
    noopSubscribe,
    () => true,
    () => false,
  );
  const session = useSyncExternalStore(sessionStore.subscribe, sessionStore.get, () => null);

  const login = useCallback(
    async (username: string, password?: string) => {
      const result = await demoLogin(username, password);
      queryClient.clear();
      sessionStore.set(result);
      return result;
    },
    [queryClient],
  );

  const logout = useCallback(() => {
    sessionStore.set(null);
    queryClient.clear();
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
