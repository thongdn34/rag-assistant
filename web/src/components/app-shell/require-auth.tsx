"use client";

import { Loader2Icon } from "lucide-react";
import { useRouter } from "next/navigation";
import { Fragment, useEffect, type ReactNode } from "react";

import { useAuth } from "@/lib/auth/session";

/** Client guard: renders children only with a session, otherwise redirects to `/login`. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const { ready, session } = useAuth();
  const router = useRouter();
  useEffect(() => {
    if (ready && !session) router.replace("/login");
  }, [ready, session, router]);
  if (!ready || !session) {
    return (
      <div className="flex flex-1 items-center justify-center" role="status" aria-label="Đang tải">
        <Loader2Icon className="size-5 animate-spin text-muted-foreground" />
      </div>
    );
  }
  // Keyed by the person: what a page remembers (a draft, an open run) never carries over to another one.
  return <Fragment key={session.user.id}>{children}</Fragment>;
}
