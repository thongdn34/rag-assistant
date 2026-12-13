"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError } from "@/lib/api/client";
import { getMe } from "@/lib/api/endpoints";
import type { User } from "@/lib/api/types";
import { SSO } from "@/lib/env";

import { sessionStore } from "./store";

/** The channel the portal's tabs tell each other about sign-ins on. The message names nobody. */
export const AUTH_CHANNEL = "mhc.auth";
type AuthChange = "signed-in" | "signed-out";

/**
 * SSO only. The session is a cookie every tab shares and no script can read, so a tab only knows who it belongs
 * to by asking `GET /me`: at start-up, when another tab says somebody signed in or out, and when this one is
 * looked at again. A different person (or nobody) takes the cached data of the one before with it.
 *
 * `asked` is false until the first answer. `signedOut` is what a logout in this tab calls.
 */
export function useSharedSignOn(): { asked: boolean; signedOut: () => void } {
  const queryClient = useQueryClient();
  const [asked, setAsked] = useState(!SSO);
  const channel = useRef<BroadcastChannel | null>(null);
  /** Only the answer to the newest question counts. */
  const latest = useRef(0);
  const shown = useRef<string | null>(null);

  useEffect(() => {
    if (!SSO) return;
    let stopped = false;
    let announced = false;
    const opened = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel(AUTH_CHANNEL);
    channel.current = opened;

    const forget = () => {
      sessionStore.set(null);
      queryClient.clear();
    };

    const show = (user: User) => {
      if (shown.current !== null && shown.current !== user.id) forget();
      shown.current = user.id;
      if (JSON.stringify(sessionStore.get()?.user) !== JSON.stringify(user)) sessionStore.set({ user });
    };

    const check = async () => {
      const mine = ++latest.current;
      let user: User | null = null;
      let refused = false;
      try {
        user = await getMe();
      } catch (error) {
        // Without an answer nothing changes (at start-up the login page is shown).
        refused = error instanceof ApiError && error.status === 401;
      }
      if (stopped || mine !== latest.current) return;
      if (user) show(user);
      else if (refused) forget();
      setAsked(true);
      // Once per page load, which is also the return from the identity provider. Never for a later check,
      // so tabs cannot keep each other asking.
      if (user && !announced) opened?.postMessage("signed-in" satisfies AuthChange);
      announced = true;
    };

    if (opened) {
      opened.onmessage = (event: MessageEvent<AuthChange>) => {
        if (event.data === "signed-out") forget();
        announced = true;
        void check();
      };
    }
    const onFocus = () => void check();
    const onVisible = () => {
      if (document.visibilityState === "visible") void check();
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    void check();

    return () => {
      stopped = true;
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
      opened?.close();
      channel.current = null;
    };
  }, [queryClient]);

  const signedOut = useCallback(() => {
    latest.current += 1; // an answer still on its way may be from before the logout
    channel.current?.postMessage("signed-out" satisfies AuthChange);
  }, []);

  return { asked, signedOut };
}
