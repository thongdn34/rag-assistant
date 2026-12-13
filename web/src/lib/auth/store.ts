import { z } from "zod";

import { userSchema, type User } from "@/lib/api/types";
import { SSO } from "@/lib/env";

/** localStorage key of the demo session (token + user). */
export const SESSION_KEY = "mhc.session";

export const sessionSchema = z.object({ token: z.string().min(1), user: userSchema });
/** `token` is the demo bearer token. With SSO the session is an HttpOnly cookie, which scripts never see. */
export type Session = { token?: string; user: User };

type Listener = () => void;
const listeners = new Set<Listener>();
let cached: Session | null | undefined;

function read(): Session | null {
  if (SSO || typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const parsed = sessionSchema.safeParse(JSON.parse(raw));
    return parsed.success ? parsed.data : null;
  } catch {
    return null;
  }
}

function emit() {
  for (const listener of listeners) listener();
}

/**
 * Module-level session store shared by the API client (token, 401 handling) and React (`useAuth`). With SSO it
 * lives in memory only and is filled from `GET /me`.
 */
export const sessionStore = {
  get(): Session | null {
    if (cached === undefined) cached = read();
    return cached;
  },
  set(session: Session | null) {
    cached = session;
    if (!SSO && typeof window !== "undefined") {
      if (session) window.localStorage.setItem(SESSION_KEY, JSON.stringify(session));
      else window.localStorage.removeItem(SESSION_KEY);
    }
    emit();
  },
  subscribe(listener: Listener): () => void {
    listeners.add(listener);
    const onStorage = (event: StorageEvent) => {
      if (!SSO && event.key === SESSION_KEY) {
        cached = read();
        listener();
      }
    };
    if (typeof window !== "undefined") window.addEventListener("storage", onStorage);
    return () => {
      listeners.delete(listener);
      if (typeof window !== "undefined") window.removeEventListener("storage", onStorage);
    };
  },
};
