"use client";

import { ChevronLeftIcon, ChevronRightIcon, Loader2Icon } from "lucide-react";
import { useId, type ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { formatNumber } from "@/lib/format";
import { runStatusLabel } from "@/lib/labels";
import { cn } from "@/lib/utils";

const ALL = "__all__";

const RUN_STATUS_CLASS: Record<string, string> = {
  running: "border-info/40 text-info",
  awaiting_approval: "border-primary/50 text-warning",
  completed: "border-success/40 text-success",
  failed: "border-destructive/40 text-destructive",
  denied: "border-destructive/40 text-destructive",
};

export function RunStatusBadge({ status }: { status: string }) {
  return (
    <Badge variant="outline" className={RUN_STATUS_CLASS[status]}>
      {runStatusLabel(status)}
    </Badge>
  );
}

/** Labelled filter select with an "all" option; `value` "" = no filter. */
export function FilterSelect({
  label,
  value,
  options,
  onChange,
  className,
}: {
  label: string;
  value: string;
  options: Record<string, string>;
  onChange: (value: string) => void;
  className?: string;
}) {
  const id = useId();
  const items = { [ALL]: "Tất cả", ...options };
  return (
    <div className={cn("grid gap-1.5", className)}>
      <label htmlFor={id} className="text-xs font-medium text-muted-foreground">
        {label}
      </label>
      <Select items={items} value={value || ALL} onValueChange={(next) => onChange(!next || next === ALL ? "" : next)}>
        <SelectTrigger id={id} className="w-44">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {Object.entries(items).map(([key, text]) => (
            <SelectItem key={key} value={key}>
              {text}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );
}

export function Pagination({
  page,
  pageSize,
  total,
  onPage,
}: {
  page: number;
  pageSize: number;
  total: number;
  onPage: (page: number) => void;
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const to = Math.min(total, page * pageSize);
  return (
    <nav aria-label="Phân trang" className="flex flex-wrap items-center justify-between gap-2">
      <p className="text-muted-foreground tabular-nums">
        {formatNumber(from)}–{formatNumber(to)} / {formatNumber(total)}
      </p>
      <div className="flex items-center gap-2">
        <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => onPage(page - 1)}>
          <ChevronLeftIcon />
          Trước
        </Button>
        <span className="text-muted-foreground tabular-nums">
          Trang {formatNumber(page)} / {formatNumber(pages)}
        </span>
        <Button variant="outline" size="sm" disabled={page >= pages} onClick={() => onPage(page + 1)}>
          Sau
          <ChevronRightIcon />
        </Button>
      </div>
    </nav>
  );
}

/** Loading / error / empty states around a query result. */
export function QueryState({
  pending,
  error,
  empty,
  emptyText,
  children,
}: {
  pending: boolean;
  error: Error | null;
  empty: boolean;
  emptyText: string;
  children: ReactNode;
}) {
  if (pending) {
    return (
      <p role="status" className="flex items-center gap-2 text-muted-foreground">
        <Loader2Icon className="size-4 animate-spin" aria-hidden /> Đang tải…
      </p>
    );
  }
  if (error) return <p className="text-destructive">{error.message}</p>;
  if (empty) return <p className="rounded-lg border bg-muted/40 p-4 text-muted-foreground">{emptyText}</p>;
  return <>{children}</>;
}

const dateTime = new Intl.DateTimeFormat("vi-VN", {
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});

export const formatDateTime = (iso: string) => dateTime.format(new Date(iso));
