"use client";

import { useRouter } from "next/navigation";
import { Suspense, useEffect } from "react";

import { AdminConsole } from "@/components/admin/admin-console";
import { useSession } from "@/lib/auth/session";

export default function AdminPage() {
  const { user } = useSession();
  const router = useRouter();
  const allowed = user.role === "admin";
  useEffect(() => {
    if (!allowed) router.replace("/chat");
  }, [allowed, router]);
  if (!allowed) return null;
  return (
    <Suspense>
      <AdminConsole />
    </Suspense>
  );
}
