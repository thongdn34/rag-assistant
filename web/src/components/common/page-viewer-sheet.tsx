"use client";

import { useQuery } from "@tanstack/react-query";
import { ChevronLeftIcon, ChevronRightIcon, Loader2Icon } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { getDocument, getDocumentPage, getDocumentPageImage } from "@/lib/api/endpoints";
import { findSnippetRange } from "@/lib/chat/highlight";
import { cn } from "@/lib/utils";

export type PageTarget = {
  documentId: string;
  page: number;
  title?: string;
  /** Citation snippet to highlight on `page`. */
  snippet?: string;
};

type Props = {
  target: PageTarget | null;
  onOpenChange: (open: boolean) => void;
};

/** Right sheet with a document page: image (fetched with auth) and text with the snippet highlighted. */
export function PageViewerSheet({ target, onOpenChange }: Props) {
  return (
    <Sheet open={target !== null} onOpenChange={onOpenChange}>
      <SheetContent
        side="right"
        className="w-full gap-0 data-[side=right]:w-full data-[side=right]:sm:max-w-[520px]"
      >
        {target && <PageViewer key={`${target.documentId}:${target.page}`} target={target} />}
      </SheetContent>
    </Sheet>
  );
}

function PageViewer({ target }: { target: PageTarget }) {
  const [page, setPage] = useState(target.page);
  const documentQuery = useQuery({
    queryKey: ["document", target.documentId],
    queryFn: () => getDocument(target.documentId),
  });
  const pageQuery = useQuery({
    queryKey: ["document", target.documentId, "page", page],
    queryFn: () => getDocumentPage(target.documentId, page),
  });

  const doc = documentQuery.data;
  const title = doc?.title ?? target.title ?? "Tài liệu";
  const pageCount = doc?.page_count ?? 0;
  const snippet = page === target.page ? target.snippet : undefined;

  return (
    <>
      <SheetHeader className="border-b pr-12">
        <SheetTitle className="leading-snug">{title}</SheetTitle>
        <SheetDescription className="flex items-center gap-2">
          <span>
            Trang {page}
            {pageCount > 0 && ` / ${pageCount}`}
          </span>
          {doc?.ocr_used && <Badge variant="outline">OCR</Badge>}
        </SheetDescription>
        <div className="mt-2 flex gap-2">
          <Button
            variant="outline"
            size="sm"
            disabled={page <= 1}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
          >
            <ChevronLeftIcon />
            Trang trước
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={pageCount > 0 ? page >= pageCount : true}
            onClick={() => setPage((p) => p + 1)}
          >
            Trang sau
            <ChevronRightIcon />
          </Button>
        </div>
      </SheetHeader>
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-4">
        <PageImage documentId={target.documentId} page={page} title={title} />
        <section aria-label="Nội dung trang">
          {pageQuery.isPending ? (
            <Loader2Icon className="size-4 animate-spin text-muted-foreground" aria-label="Đang tải nội dung" />
          ) : pageQuery.data ? (
            <HighlightedText text={pageQuery.data.text} snippet={snippet} />
          ) : (
            <p className="text-muted-foreground">Không tải được nội dung trang.</p>
          )}
        </section>
      </div>
    </>
  );
}

/** A document page image fetched with auth (blob URL), with loading and missing states. */
export function PageImage({
  documentId,
  page,
  title,
  className,
}: {
  documentId: string;
  page: number;
  title: string;
  className?: string;
}) {
  const imageUrl = usePageImage(documentId, page);
  return (
    <figure className={cn("shrink-0 overflow-hidden rounded-lg border bg-muted", className)}>
      {imageUrl.status === "ready" ? (
        // eslint-disable-next-line @next/next/no-img-element -- blob URL fetched with auth
        <img src={imageUrl.url} alt={`${title}, trang ${page}`} className="h-auto w-full" />
      ) : (
        <div className="flex aspect-[3/4] items-center justify-center text-muted-foreground">
          {imageUrl.status === "loading" ? (
            <Loader2Icon className="size-5 animate-spin" aria-label="Đang tải ảnh trang" />
          ) : (
            <span>Không có ảnh trang.</span>
          )}
        </div>
      )}
    </figure>
  );
}

function HighlightedText({ text, snippet }: { text: string; snippet?: string }) {
  const range = useMemo(() => (snippet ? findSnippetRange(text, snippet) : null), [text, snippet]);
  if (!range) return <p className="leading-relaxed whitespace-pre-wrap">{text}</p>;
  const [start, end] = range;
  return (
    <p className="leading-relaxed whitespace-pre-wrap">
      {text.slice(0, start)}
      <mark className="rounded-sm bg-primary/20 text-foreground">
        {text.slice(start, end)}
      </mark>
      {text.slice(end)}
    </p>
  );
}

type ImageState = { status: "loading" } | { status: "ready"; url: string } | { status: "error" };

function usePageImage(documentId: string, page: number): ImageState {
  const query = useQuery({
    queryKey: ["document", documentId, "image", page],
    queryFn: ({ signal }) => getDocumentPageImage(documentId, page, signal),
    staleTime: 60 * 60 * 1000,
  });
  const [url, setUrl] = useState<{ blob: Blob; url: string } | null>(null);
  useEffect(() => {
    if (!query.data) return;
    const objectUrl = URL.createObjectURL(query.data);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- object URL lifecycle tied to the blob
    setUrl({ blob: query.data, url: objectUrl });
    return () => URL.revokeObjectURL(objectUrl);
  }, [query.data]);
  if (query.isError) return { status: "error" };
  if (url && url.blob === query.data) return { status: "ready", url: url.url };
  return { status: "loading" };
}
