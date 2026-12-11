"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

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
    <div className="mx-auto w-full max-w-5xl px-4 py-8">
      <h1 className="text-xl font-semibold">Quản trị</h1>
      <p className="mt-2 text-muted-foreground">Sắp ra mắt</p>
    </div>
  );
}
