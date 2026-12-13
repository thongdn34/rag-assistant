"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { getErpScreenshot, listErpRuns } from "@/lib/api/endpoints";
import type { ErpRun } from "@/lib/api/types";
import { ERP_ACTION_LABELS, ERP_KIND_LABELS, ERP_STATUS_LABELS, humanizeArgs } from "@/lib/labels";

import { formatDateTime, Pagination, QueryState } from "./common";

const PAGE_SIZE = 20;

const STATUS_CLASS: Record<string, string> = {
  drafted: "border-info/40 text-info",
  submitted: "border-success/40 text-success",
  failed: "border-destructive/40 text-destructive",
  unknown: "border-primary/50 text-warning",
};

const label = (labels: Record<string, string>, key: string) => labels[key] ?? key;

function StatusBadge({ status }: { status: string }) {
  return (
    <Badge variant="outline" className={STATUS_CLASS[status]}>
      {label(ERP_STATUS_LABELS, status)}
    </Badge>
  );
}

/** Every run of the browser agent on the ERP: values, steps, refused requests and the screenshot. */
export function ErpTab() {
  const [page, setPage] = useState(1);
  const [open, setOpen] = useState<ErpRun | null>(null);
  const query = useQuery({
    queryKey: ["admin", "erp-runs", { page }],
    queryFn: () => listErpRuns({ page, pageSize: PAGE_SIZE }),
    placeholderData: keepPreviousData,
  });

  return (
    <div className="grid gap-4">
      <QueryState
        pending={query.isPending}
        error={query.error}
        empty={(query.data?.items.length ?? 0) === 0}
        emptyText="Trình duyệt tự động chưa chạy lần nào."
      >
        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Thời gian</TableHead>
                <TableHead>Người dùng</TableHead>
                <TableHead>Phiếu</TableHead>
                <TableHead>Thao tác</TableHead>
                <TableHead>Kết quả</TableHead>
                <TableHead>Số phiếu ERP</TableHead>
                <TableHead className="text-right">Yêu cầu bị chặn</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data?.items.map((run) => (
                <TableRow key={run.id} className="cursor-pointer" onClick={() => setOpen(run)}>
                  <TableCell className="tabular-nums">
                    <button
                      type="button"
                      className="rounded-sm text-left hover:underline"
                      aria-label={`Xem lượt trình duyệt lúc ${formatDateTime(run.created_at)}`}
                      onClick={(event) => {
                        event.stopPropagation();
                        setOpen(run);
                      }}
                    >
                      {formatDateTime(run.created_at)}
                    </button>
                  </TableCell>
                  <TableCell>{run.username ?? "—"}</TableCell>
                  <TableCell>{label(ERP_KIND_LABELS, run.kind)}</TableCell>
                  <TableCell>{label(ERP_ACTION_LABELS, run.action)}</TableCell>
                  <TableCell>
                    <StatusBadge status={run.status} />
                  </TableCell>
                  <TableCell>{run.reference ?? "—"}</TableCell>
                  <TableCell className="text-right tabular-nums">{run.blocked.length}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
        {query.data && (
          <Pagination page={page} pageSize={PAGE_SIZE} total={query.data.total} onPage={setPage} />
        )}
      </QueryState>
      <Sheet open={open !== null} onOpenChange={(next) => !next && setOpen(null)}>
        <SheetContent
          side="right"
          className="w-full gap-0 data-[side=right]:w-full data-[side=right]:sm:max-w-[520px]"
        >
          {open && <ErpRunDetail key={open.id} run={open} />}
        </SheetContent>
      </Sheet>
    </div>
  );
}

function ErpRunDetail({ run }: { run: ErpRun }) {
  return (
    <>
      <SheetHeader className="border-b pr-12">
        <SheetTitle className="leading-snug">
          {label(ERP_ACTION_LABELS, run.action)}: {label(ERP_KIND_LABELS, run.kind)}
        </SheetTitle>
        <SheetDescription render={<div />} className="flex flex-wrap items-center gap-2">
          <span>{run.user_full_name ?? run.username ?? "—"}</span>
          <span aria-hidden>·</span>
          <span className="tabular-nums">{formatDateTime(run.created_at)}</span>
          <StatusBadge status={run.status} />
        </SheetDescription>
      </SheetHeader>
      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto p-4">
        {run.error && <p className="text-destructive">{run.error}</p>}
        <section aria-label="Giá trị">
          <h3 className="mb-2 font-semibold">Giá trị</h3>
          <dl className="grid grid-cols-[minmax(0,max-content)_1fr] gap-x-4 gap-y-1">
            {humanizeArgs(run.entry).map((item) => (
              <div key={item.key} className="contents">
                <dt className="text-muted-foreground">{item.label}</dt>
                <dd className="min-w-0 break-words">{item.value || "—"}</dd>
              </div>
            ))}
          </dl>
        </section>
        <section aria-label="Các bước">
          <h3 className="mb-2 font-semibold">Các bước</h3>
          <ol className="list-decimal space-y-1 pl-5">
            {run.steps.map((step, index) => (
              <li key={index} className={step.ok ? undefined : "text-destructive"}>
                <code>{step.name}</code>
                {step.detail && <span className="text-muted-foreground"> {step.detail}</span>}
              </li>
            ))}
          </ol>
        </section>
        {run.blocked.length > 0 && (
          <section aria-label="Yêu cầu bị chặn">
            <h3 className="mb-2 font-semibold">Yêu cầu bị chặn</h3>
            <ul className="space-y-1">
              {run.blocked.map((item, index) => (
                <li key={index} className="break-all">
                  <code>{item.method}</code> {item.url}
                </li>
              ))}
            </ul>
          </section>
        )}
        {run.has_screenshot && (
          <section aria-label="Ảnh chụp">
            <h3 className="mb-2 font-semibold">Ảnh chụp</h3>
            <Screenshot id={run.id} />
          </section>
        )}
      </div>
    </>
  );
}

function Screenshot({ id }: { id: string }) {
  const query = useQuery({
    queryKey: ["admin", "erp-runs", id, "screenshot"],
    queryFn: ({ signal }) => getErpScreenshot(id, signal),
    staleTime: 60 * 60 * 1000,
  });
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!query.data) return;
    const objectUrl = URL.createObjectURL(query.data);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- object URL lifecycle tied to the blob
    setUrl(objectUrl);
    return () => URL.revokeObjectURL(objectUrl);
  }, [query.data]);
  if (query.isError) return <p className="text-destructive">Không tải được ảnh chụp.</p>;
  if (!url) return <p className="text-muted-foreground">Đang tải…</p>;
  // eslint-disable-next-line @next/next/no-img-element -- authorized blob URL, not an optimizable asset
  return <img src={url} alt="Ảnh chụp trang ERP" className="w-full rounded-lg border" />;
}
