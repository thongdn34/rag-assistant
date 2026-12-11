"use client";

import { Loader2Icon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { RoleBadge } from "@/components/common/role-badge";
import { ApiError } from "@/lib/api/client";
import type { Role } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/session";
import { initials } from "@/lib/format";
import { departmentLabel } from "@/lib/labels";

/** Demo accounts shown before login (labels only; the real user comes from the login response). */
const DEMO_USERS: {
  username: string;
  fullName: string;
  title: string;
  role: Role;
  department: string;
  projects: string[];
}[] = [
  {
    username: "an.nguyen",
    fullName: "Nguyễn Văn An",
    title: "Kỹ sư công trường",
    role: "engineer",
    department: "construction",
    projects: ["MHC-A"],
  },
  {
    username: "lan.tran",
    fullName: "Trần Thị Lan",
    title: "Chuyên viên nhân sự",
    role: "hr",
    department: "hr",
    projects: [],
  },
  {
    username: "minh.le",
    fullName: "Lê Quang Minh",
    title: "Quản trị hệ thống",
    role: "admin",
    department: "it",
    projects: ["MHC-A", "MHC-B"],
  },
];

export default function LoginPage() {
  const { ready, session, login } = useAuth();
  const router = useRouter();
  const [pending, setPending] = useState<string | null>(null);

  useEffect(() => {
    if (ready && session) router.replace("/chat");
  }, [ready, session, router]);

  async function signIn(username: string) {
    setPending(username);
    try {
      await login(username);
      router.replace("/chat");
    } catch (error) {
      toast.error(error instanceof ApiError ? error.message : "Đăng nhập thất bại.");
      setPending(null);
    }
  }

  return (
    <main className="flex flex-1 items-center justify-center px-4 py-12">
      <div className="w-full max-w-[880px]">
        <h1 className="text-2xl font-semibold tracking-tight">
          MHC <span className="text-primary">Trợ lý</span>
        </h1>
        <p className="mt-2 text-muted-foreground">
          Bản demo nền tảng AI Agent nội bộ cho doanh nghiệp xây dựng — dữ liệu hoàn toàn hư cấu
        </p>
        <ul className="mt-8 grid grid-cols-1 gap-4 md:grid-cols-3" aria-label="Chọn tài khoản demo">
          {DEMO_USERS.map((user) => (
            <li key={user.username} className="flex">
              <button
                type="button"
                onClick={() => signIn(user.username)}
                disabled={pending !== null}
                aria-label={`Đăng nhập với ${user.fullName} (${user.title})`}
                className="flex w-full flex-col items-start gap-4 rounded-lg border bg-card p-4 text-left transition-colors hover:border-primary focus-visible:border-primary disabled:cursor-wait disabled:opacity-70"
              >
                <span className="flex w-full items-center gap-3">
                  <span
                    aria-hidden
                    className="flex size-10 shrink-0 items-center justify-center rounded-full bg-muted text-sm font-semibold"
                  >
                    {initials(user.fullName)}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{user.fullName}</span>
                    <span className="block truncate text-muted-foreground">{user.title}</span>
                  </span>
                  {pending === user.username && (
                    <Loader2Icon className="size-4 animate-spin text-muted-foreground" aria-hidden />
                  )}
                </span>
                <span className="flex flex-col gap-2 text-muted-foreground">
                  <RoleBadge role={user.role} />
                  <span>{departmentLabel(user.department)}</span>
                  <span>Dự án: {user.projects.length > 0 ? user.projects.join(", ") : "—"}</span>
                </span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </main>
  );
}
