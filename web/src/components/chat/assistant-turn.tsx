"use client";

import { AlertCircleIcon, FileTextIcon, Loader2Icon } from "lucide-react";
import { memo } from "react";

import type { Citation } from "@/lib/api/types";
import { stripDocTags } from "@/lib/chat/citations";
import { toolActivity } from "@/lib/labels";
import { activeTool, initialRunState, type RunState } from "@/lib/sse/reducer";

import { ApprovalCard } from "./approval-card";
import { useChatActions } from "./chat-context";
import { FeedbackBar } from "./feedback-bar";
import { AssistantMarkdown } from "./markdown";
import { turnPhase, type Turn } from "./turns";

type Props = {
  turn: Turn;
  run: RunState | undefined;
  selected: boolean;
  onSelect: (runId: string) => void;
};

export const TurnView = memo(function TurnView({ turn, run, selected, onSelect }: Props) {
  return (
    <div className="flex flex-col gap-4">
      {turn.userText && (
        <div className="flex justify-end">
          <p className="max-w-[80%] rounded-xl bg-muted px-4 py-2 leading-[1.6] break-words whitespace-pre-wrap">
            {turn.userText}
          </p>
        </div>
      )}
      {turn.runId && (
        <AssistantTurn
          runId={turn.runId}
          turn={turn}
          run={run ?? initialRunState}
          selected={selected}
          onSelect={onSelect}
        />
      )}
    </div>
  );
});

function AssistantTurn({
  runId,
  turn,
  run,
  selected,
  onSelect,
}: {
  runId: string;
  turn: Turn;
  run: RunState;
  selected: boolean;
  onSelect: (runId: string) => void;
}) {
  const { openCitation } = useChatActions();
  const phase = turnPhase(run.phase, turn.runStatus);
  const stored = turn.assistant;
  const final = stored
    ? { text: stored.content, citations: stored.citations }
    : run.final
      ? { text: run.final.text, citations: run.final.citations }
      : null;
  const streaming = !final && (phase === "running" || phase === "awaiting_approval");
  const streamText = streaming && run.stream ? stripDocTags(run.stream.text).trim() : "";
  const tool = streaming ? activeTool(run) : null;

  return (
    <article
      aria-label="Câu trả lời của trợ lý"
      aria-current={selected ? "true" : undefined}
      onClick={() => onSelect(runId)}
      onFocus={() => onSelect(runId)}
      className="flex flex-col gap-3"
    >
      {run.approvals.map((approval) => (
        <ApprovalCard key={approval.approvalId} runId={runId} approval={approval} />
      ))}
      {final ? (
        <>
          <AssistantMarkdown text={final.text} citations={final.citations} onCitation={openCitation} />
          {final.citations.length > 0 && (
            <CitationChips citations={final.citations} onOpen={openCitation} />
          )}
        </>
      ) : (
        streamText && <AssistantMarkdown text={streamText} />
      )}
      {streaming && phase === "running" && (
        <p role="status" className="flex items-center gap-2 text-muted-foreground">
          <Loader2Icon className="size-4 animate-spin" aria-hidden />
          {tool ? toolActivity(tool) : "Đang xử lý…"}
        </p>
      )}
      {phase === "failed" && !final && (
        <p role="alert" className="flex items-start gap-2 text-destructive">
          <AlertCircleIcon className="mt-0.5 size-4 shrink-0" aria-hidden />
          {run.error ?? "Lượt chạy thất bại."}
        </p>
      )}
      {final && phase === "completed" && (
        <FeedbackBar runId={runId} text={final.text} initial={stored?.feedback ?? null} />
      )}
    </article>
  );
}

function CitationChips({
  citations,
  onOpen,
}: {
  citations: readonly Citation[];
  onOpen: (citation: Citation) => void;
}) {
  return (
    <ul className="flex flex-wrap gap-2" aria-label="Nguồn trích dẫn">
      {citations.map((citation) => (
        <li key={citation.n} className="max-w-full">
          <button
            type="button"
            onClick={(event) => {
              event.stopPropagation();
              onOpen(citation);
            }}
            className="flex max-w-full items-center gap-1.5 rounded-lg border bg-background px-2 py-1 text-left text-xs transition-colors hover:border-primary"
          >
            <FileTextIcon className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
            <span className="truncate">
              {citation.title} · tr. {citation.page}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}
