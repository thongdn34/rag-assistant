"use client";

import { useQuery } from "@tanstack/react-query";
import { Loader2Icon } from "lucide-react";
import { useState } from "react";

import { PageViewerSheet, type PageTarget } from "@/components/common/page-viewer-sheet";
import { Badge } from "@/components/ui/badge";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { getDocument, listDocuments } from "@/lib/api/endpoints";
import type { DocumentSummary } from "@/lib/api/types";
import { formatDate } from "@/lib/format";
import { aclGroupLabel, docTypeLabel } from "@/lib/labels";

import { UploadDialog } from "./upload-dialog";

const isProcessing = (doc: DocumentSummary) => doc.status === "processing" || doc.status === "pending";

export function DocumentsPage() {
  const [viewer, setViewer] = useState<PageTarget | null>(null);
  const query = useQuery({
    queryKey: ["documents"],
    queryFn: listDocuments,
    refetchInterval: (q) => (q.state.data?.some(isProcessing) ? 3000 : false),
  });

  function open(doc: DocumentSummary) {
    if (doc.status !== "ready" || doc.page_count < 1) return;
    setViewer({ documentId: doc.id, page: 1, title: doc.title });
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-6 px-4 py-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="text-xl font-semibold">Tài liệu</h1>
        <UploadDialog />
      </div>
      {query.isPending ? (
        <div role="status" className="flex items-center gap-2 text-muted-foreground">
          <Loader2Icon className="size-4 animate-spin" /> Đang tải danh sách tài liệu…
        </div>
      ) : query.isError ? (
        <p className="text-destructive">{query.error.message}</p>
      ) : query.data.length === 0 ? (
        <p className="text-muted-foreground">Chưa có tài liệu nào.</p>
      ) : (
        <div className="rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Tiêu đề</TableHead>
                <TableHead>Dự án</TableHead>
                <TableHead>Loại</TableHead>
                <TableHead>Quyền truy cập</TableHead>
                <TableHead className="text-right">Số trang</TableHead>
                <TableHead>OCR</TableHead>
                <TableHead>Trạng thái</TableHead>
                <TableHead>Ngày tải</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {query.data.map((doc) => {
                const openable = doc.status === "ready" && doc.page_count > 0;
                return (
                  <TableRow
                    key={doc.id}
                    onClick={() => open(doc)}
                    className={openable ? "cursor-pointer" : undefined}
                  >
                    <TableCell className="max-w-80 font-medium whitespace-normal">
                      {openable ? (
                        <button
                          type="button"
                          className="rounded-sm text-left hover:underline"
                          onClick={(event) => {
                            event.stopPropagation();
                            open(doc);
                          }}
                        >
                          {doc.title}
                        </button>
                      ) : (
                        doc.title
                      )}
                    </TableCell>
                    <TableCell>{doc.project_code ?? "—"}</TableCell>
                    <TableCell>{docTypeLabel(doc.doc_type)}</TableCell>
                    <TableCell>{aclGroupLabel(doc.acl_group)}</TableCell>
                    <TableCell className="text-right tabular-nums">{doc.page_count || "—"}</TableCell>
                    <TableCell>{doc.ocr_used ? <Badge variant="outline">OCR</Badge> : null}</TableCell>
                    <TableCell>
                      <DocumentStatus doc={doc} />
                    </TableCell>
                    <TableCell className="tabular-nums">{formatDate(doc.created_at)}</TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
      </div>
      <PageViewerSheet target={viewer} onOpenChange={(next) => !next && setViewer(null)} />
    </div>
  );
}

function DocumentStatus({ doc }: { doc: DocumentSummary }) {
  if (isProcessing(doc)) {
    return (
      <span className="flex items-center gap-1.5 text-muted-foreground">
        <Loader2Icon className="size-3.5 animate-spin" aria-hidden />
        Đang xử lý
      </span>
    );
  }
  if (doc.status === "failed") return <FailedStatus id={doc.id} />;
  return <span className="text-success">Sẵn sàng</span>;
}

function FailedStatus({ id }: { id: string }) {
  const detail = useQuery({ queryKey: ["document", id], queryFn: () => getDocument(id) });
  return (
    <Tooltip>
      <TooltipTrigger
        render={<button type="button" className="rounded-sm text-destructive underline decoration-dotted" />}
        onClick={(event) => event.stopPropagation()}
      >
        Lỗi
      </TooltipTrigger>
      <TooltipContent>{detail.data?.error ?? "Xử lý tài liệu thất bại."}</TooltipContent>
    </Tooltip>
  );
}
