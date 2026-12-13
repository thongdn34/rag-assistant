"use client";

import { Loader2Icon } from "lucide-react";
import { useRouter } from "next/navigation";
import { Suspense, useEffect, useState, type FormEvent } from "react";
import { toast } from "sonner";

import { PublicDemoNotice } from "@/components/app-shell/public-demo-notice";
import { SsoLogin } from "@/components/auth/sso-login";
import { RoleBadge } from "@/components/common/role-badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError } from "@/lib/api/client";
import type { Role } from "@/lib/api/types";
import { useDemoConfig } from "@/lib/auth/demo-config";
import { useAuth } from "@/lib/auth/session";
import { SSO } from "@/lib/env";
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
  if (!SSO) return <DemoLogin />;
  // `useSearchParams` needs a Suspense boundary above it.
  return (
    <Suspense>
      <SsoLogin />
    </Suspense>
  );
}

function DemoLogin() {
  const { ready, session, login } = useAuth();
  const router = useRouter();
  const [pending, setPending] = useState<string | null>(null);
  const [passwordFor, setPasswordFor] = useState<string | null>(null);
  const [password, setPassword] = useState("");
  const adminLogin = useDemoConfig()?.admin_login;

  useEffect(() => {
    if (ready && session) router.replace("/chat");
  }, [ready, session, router]);

  async function signIn(username: string, secret?: string) {
    setPending(username);
    try {
      await login(username, secret);
      router.replace("/chat");
    } catch (error) {
      toast.error(error instanceof ApiError ? error.message : "Đăng nhập thất bại.");
      setPending(null);
    }
  }

  function choose(username: string, role: Role) {
    if (role === "admin" && adminLogin === "password") setPasswordFor(username);
    else void signIn(username);
  }

  function submitPassword(event: FormEvent) {
    event.preventDefault();
    if (passwordFor && password) void signIn(passwordFor, password);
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
        <PublicDemoNotice className="mt-4 rounded-md" />
        <ul className="mt-8 grid grid-cols-1 gap-4 md:grid-cols-3" aria-label="Chọn tài khoản demo">
          {DEMO_USERS.map((user) => (
            <li key={user.username} className="flex">
              <button
                type="button"
                onClick={() => choose(user.username, user.role)}
                disabled={pending !== null || (user.role === "admin" && adminLogin === "disabled")}
                aria-label={`Đăng nhập với ${user.fullName} (${user.title})`}
                className="flex w-full flex-col items-start gap-4 rounded-lg border bg-card p-4 text-left transition-colors hover:border-primary focus-visible:border-primary disabled:cursor-not-allowed disabled:opacity-70"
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
                  {user.role === "admin" && adminLogin === "disabled" && (
                    <span>Không mở trong bản demo công khai</span>
                  )}
                </span>
              </button>
            </li>
          ))}
        </ul>
        {passwordFor && (
          <form onSubmit={submitPassword} className="mt-4 flex max-w-sm flex-col gap-2">
            <Label htmlFor="admin-password">Mật khẩu quản trị cho {passwordFor}</Label>
            <div className="flex gap-2">
              <Input
                id="admin-password"
                type="password"
                autoComplete="current-password"
                autoFocus
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
              <Button type="submit" disabled={!password || pending !== null}>
                Đăng nhập
              </Button>
            </div>
          </form>
        )}
      </div>
    </main>
  );
}
