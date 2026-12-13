"use client";

import { useDemoConfig } from "@/lib/auth/demo-config";
import { cn } from "@/lib/utils";

/** Visitors of a public demo share the accounts, so they are warned before typing anything. */
export function PublicDemoNotice({ className }: { className?: string }) {
  if (!useDemoConfig()?.public_demo) return null;
  return (
    <p role="note" className={cn("bg-primary/8 px-4 py-2 text-center text-xs text-warning", className)}>
      Bản demo công khai: người khác có thể thấy nội dung bạn nhập, dữ liệu được xoá hằng đêm. Không tải lên
      tài liệu hay thông tin thật.
    </p>
  );
}
