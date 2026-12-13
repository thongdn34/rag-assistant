"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { useEffect } from "react";

import { Button } from "@/components/ui/button";
import { apiUrl } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/session";

/** The fixed codes of `GET /auth/oidc/callback` (SPEC §7). Anything else in the address is ignored. */
const ERRORS = new Map([
  ["failed", "Đăng nhập không thành công. Vui lòng thử lại."],
  ["no_role", "Tài khoản của bạn chưa được cấp quyền dùng trợ lý. Vui lòng liên hệ bộ phận IT."],
  ["disabled", "Tài khoản của bạn đã bị khoá trong trợ lý. Vui lòng liên hệ bộ phận IT."],
  ["unavailable", "Chưa kết nối được máy chủ đăng nhập của công ty. Vui lòng thử lại sau."],
  ["busy", "Đang có quá nhiều lượt đăng nhập. Vui lòng đợi một phút rồi thử lại."],
]);

/**
 * Sign-in with the company account: one button that sends the whole page to the api, which sends it to the
 * identity provider. Never automatic, so a refused account does not loop. Not a form: the CSP's
 * `form-action 'self'` would also block the redirect to the provider.
 */
export function SsoLogin() {
  const { ready, session } = useAuth();
  const router = useRouter();
  const error = ERRORS.get(useSearchParams().get("error") ?? "");

  useEffect(() => {
    if (ready && session) router.replace("/chat");
  }, [ready, session, router]);

  return (
    <main className="flex flex-1 items-center justify-center px-4 py-12">
      <div className="flex w-full max-w-sm flex-col gap-4">
        <h1 className="text-2xl font-semibold tracking-tight">
          MHC <span className="text-primary">Trợ lý</span>
        </h1>
        <p className="text-muted-foreground">Trợ lý AI nội bộ cho doanh nghiệp xây dựng</p>
        {error && (
          <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-4 py-2 text-sm">
            {error}
          </p>
        )}
        <Button size="lg" onClick={() => window.location.assign(apiUrl("/auth/oidc/login"))}>
          Đăng nhập bằng tài khoản công ty
        </Button>
      </div>
    </main>
  );
}
