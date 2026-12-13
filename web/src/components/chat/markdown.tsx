"use client";

import { memo, useMemo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

import type { Citation } from "@/lib/api/types";
import { citationFromHref, linkCitationMarkers } from "@/lib/chat/citations";

type Props = {
  text: string;
  citations?: readonly Citation[];
  onCitation?: (citation: Citation) => void;
};

/** Assistant Markdown (GFM, raw HTML skipped); `[n]` markers become superscript citation buttons. */
export const AssistantMarkdown = memo(function AssistantMarkdown({ text, citations = [], onCitation }: Props) {
  const byNumber = useMemo(() => new Map(citations.map((c) => [c.n, c])), [citations]);
  const source = useMemo(() => linkCitationMarkers(text, new Set(byNumber.keys())), [text, byNumber]);
  const components = useMemo<Components>(
    () => ({
      a({ href, children }) {
        const n = citationFromHref(href);
        const citation = n !== null ? byNumber.get(n) : undefined;
        if (citation) {
          return (
            <sup className="mx-0.5">
              <button
                type="button"
                onClick={(event) => {
                  event.stopPropagation();
                  onCitation?.(citation);
                }}
                aria-label={`Trích dẫn ${citation.n}: ${citation.title}, trang ${citation.page}`}
                className="inline-flex h-4 min-w-4 items-center justify-center rounded-sm bg-muted px-1 text-[10px] font-medium text-foreground tabular-nums no-underline hover:bg-primary hover:text-primary-foreground"
              >
                {citation.n}
              </button>
            </sup>
          );
        }
        // Not clickable: an injected document could put data in a URL.
        const label = String(children);
        return (
          <span className="break-all">
            {children}
            {href && href !== label ? ` (${href})` : null}
          </span>
        );
      },
    }),
    [byNumber, onCitation],
  );
  return (
    <div className="markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]} skipHtml components={components}>
        {source}
      </ReactMarkdown>
    </div>
  );
});
