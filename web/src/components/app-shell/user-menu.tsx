"use client";

import { ChevronDownIcon, LogOutIcon } from "lucide-react";
import { useRouter } from "next/navigation";

import { RoleBadge } from "@/components/common/role-badge";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useAuth, useSession } from "@/lib/auth/session";
import { SSO } from "@/lib/env";
import { departmentLabel } from "@/lib/labels";

export function UserMenu() {
  const { user } = useSession();
  const { logout } = useAuth();
  const router = useRouter();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={<Button variant="ghost" className="h-9 gap-2 px-2" aria-label={`Tài khoản: ${user.full_name}`} />}
      >
        <span className="hidden max-w-40 truncate sm:inline">{user.full_name}</span>
        <RoleBadge role={user.role} />
        <ChevronDownIcon className="text-muted-foreground" />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-60">
        <DropdownMenuGroup>
          <DropdownMenuLabel className="flex flex-col gap-1 py-2 text-sm font-normal text-foreground">
            <span className="font-medium">{user.full_name}</span>
            <span className="flex items-center gap-2 text-xs text-muted-foreground">
              <RoleBadge role={user.role} />
              {departmentLabel(user.department_code)}
            </span>
          </DropdownMenuLabel>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          onClick={() => {
            void logout();
            // With SSO the session ends on the server first and the browser then leaves for the provider.
            if (!SSO) router.replace("/login");
          }}
        >
          <LogOutIcon />
          Đăng xuất
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
