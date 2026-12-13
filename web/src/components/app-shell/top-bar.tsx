"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { useSession } from "@/lib/auth/session";
import { cn } from "@/lib/utils";

import { ThemeToggle } from "./theme-toggle";
import { UserMenu } from "./user-menu";

const NAV = [
  { href: "/chat", label: "Trợ lý" },
  { href: "/documents", label: "Tài liệu" },
  { href: "/extract", label: "Trích xuất biên bản" },
  { href: "/meetings", label: "Biên bản họp", roles: ["engineer", "admin"] },
  { href: "/admin", label: "Quản trị", roles: ["admin"] },
] as const;

export function TopBar() {
  const pathname = usePathname();
  const { user } = useSession();
  const links = NAV.filter(
    (item) => !("roles" in item) || (item.roles as readonly string[]).includes(user.role),
  );
  return (
    <header className="sticky top-0 z-40 flex h-14 shrink-0 items-center gap-4 border-b bg-background px-4">
      <Link href="/chat" className="shrink-0 rounded-sm text-base font-semibold tracking-tight">
        MHC <span className="text-primary">Trợ lý</span>
      </Link>
      <nav aria-label="Điều hướng chính" className="min-w-0 flex-1 overflow-x-auto">
        <ul className="flex h-14 items-stretch gap-1">
          {links.map((item) => {
            const active = pathname === item.href || pathname.startsWith(`${item.href}/`);
            return (
              <li key={item.href} className="flex">
                <Link
                  href={item.href}
                  aria-current={active ? "page" : undefined}
                  className={cn(
                    "flex items-center border-b-2 px-2 whitespace-nowrap transition-colors",
                    active
                      ? "border-primary text-foreground"
                      : "border-transparent text-muted-foreground hover:text-foreground",
                  )}
                >
                  {item.label}
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="flex shrink-0 items-center gap-1">
        <ThemeToggle />
        <UserMenu />
      </div>
    </header>
  );
}
