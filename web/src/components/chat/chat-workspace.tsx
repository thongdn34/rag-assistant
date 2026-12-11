"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ActivityIcon, Loader2Icon, PanelLeftIcon } from "lucide-react";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { PageViewerSheet, type PageTarget } from "@/components/common/page-viewer-sheet";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { ApiError } from "@/lib/api/client";
import { createRun, decideApproval, getConversation } from "@/lib/api/endpoints";
import type { Citation } from "@/lib/api/types";
import { useSession } from "@/lib/auth/session";
import type { RunEvent } from "@/lib/sse/events";
import { isActivePhase } from "@/lib/sse/reducer";

import { TurnView } from "./assistant-turn";
import { ChatActionsContext, type ChatActions, type Decision } from "./chat-context";
import { Composer } from "./composer";
import { ConversationList } from "./conversation-list";
import { EmptyState } from "./empty-state";
import { TracePanel } from "./trace-panel";
import { buildTurns, turnPhase, type PendingTurn } from "./turns";
import { useRunStreams } from "./use-run-streams";

const NEAR_BOTTOM_PX = 160;

/** `/chat` and `/chat/[conversationId]`: conversations | chat | agent trace (SPEC §9). */
export function ChatWorkspace() {
  const params = useParams<{ conversationId?: string }>();
  const conversationId = params.conversationId ?? null;
  const router = useRouter();
  const queryClient = useQueryClient();
  const { user } = useSession();

  const [pending, setPending] = useState<PendingTurn[]>([]);
  const [selection, setSelection] = useState<{ conversationId: string | null; runId: string } | null>(null);
  const [decisions, setDecisions] = useState<Record<string, Decision>>({});
  const [viewer, setViewer] = useState<PageTarget | null>(null);
  const [sending, setSending] = useState(false);
  const [listOpen, setListOpen] = useState(false);
  const [traceOpen, setTraceOpen] = useState(false);

  const conversation = useQuery({
    queryKey: ["conversation", conversationId],
    queryFn: () => getConversation(conversationId as string),
    enabled: conversationId !== null,
  });

  const onEvent = useCallback((_runId: string, event: RunEvent, live: boolean) => {
    if (live && event.type === "learning.proposed") {
      const what = event.data.kind === "experience" ? "kinh nghiệm" : "kỹ năng";
      toast(`Đã đề xuất ${what} mới: ${event.data.name} — chờ quản trị viên duyệt`, { id: event.data.id });
    }
  }, []);
  const onEnded = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ["conversation"] });
    void queryClient.invalidateQueries({ queryKey: ["conversations"] });
  }, [queryClient]);
  const { runs, watch } = useRunStreams({ onEvent, onEnded });

  const turns = useMemo(
    () =>
      buildTurns(
        conversationId ? (conversation.data?.messages ?? []) : [],
        pending.filter((p) => p.conversationId === conversationId),
      ),
    [conversationId, conversation.data, pending],
  );

  // Replay every run of the open conversation (trace + inline approvals); follow active ones live.
  useEffect(() => {
    for (const turn of turns) {
      if (turn.runId) watch(turn.runId, { live: isActivePhase(turnPhase(undefined, turn.runStatus)) });
    }
  }, [turns, watch]);

  const runIds = turns.flatMap((turn) => (turn.runId ? [turn.runId] : []));
  const selectedRunId =
    selection && selection.conversationId === conversationId && runIds.includes(selection.runId)
      ? selection.runId
      : (runIds.at(-1) ?? null);
  const selectedIndex = turns.findIndex((turn) => turn.runId === selectedRunId);
  const selectedTurn = selectedIndex >= 0 ? turns[selectedIndex] : null;
  const selectedPhase = selectedTurn
    ? turnPhase(runs[selectedTurn.runId ?? ""]?.phase, selectedTurn.runStatus)
    : "idle";
  const priorMessages = turns
    .slice(0, Math.max(0, selectedIndex))
    .reduce((count, turn) => count + (turn.userText ? 1 : 0) + (turn.assistant ? 1 : 0), 0);

  const phases = turns.map((turn) => turnPhase(turn.runId ? runs[turn.runId]?.phase : undefined, turn.runStatus));
  const busy = phases.some(isActivePhase);
  const awaitingApproval = phases.includes("awaiting_approval");

  const selectRun = useCallback(
    (runId: string) => setSelection({ conversationId, runId }),
    [conversationId],
  );

  const decide = useCallback(
    async (runId: string, approvalId: string, approve: boolean, comment?: string) => {
      setDecisions((d) => ({ ...d, [approvalId]: { approve, pending: true } }));
      try {
        await decideApproval(runId, approve, comment);
        setDecisions((d) => ({ ...d, [approvalId]: { approve, pending: false } }));
      } catch (error) {
        setDecisions((d) => {
          const next = { ...d };
          delete next[approvalId];
          return next;
        });
        toast.error(error instanceof ApiError ? error.message : "Không gửi được quyết định duyệt.");
      }
    },
    [],
  );

  const openCitation = useCallback((citation: Citation) => {
    setViewer({
      documentId: citation.document_id,
      page: citation.page,
      title: citation.title,
      snippet: citation.snippet,
    });
  }, []);

  const actions = useMemo<ChatActions>(
    () => ({ openCitation, decide: (...args) => void decide(...args), decisions }),
    [openCitation, decide, decisions],
  );

  async function send(text: string): Promise<boolean> {
    setSending(true);
    try {
      const created = await createRun(text, conversationId ?? undefined);
      setPending((p) => [...p, { conversationId: created.conversation_id, runId: created.run_id, content: text }]);
      watch(created.run_id, { live: true });
      setSelection({ conversationId: created.conversation_id, runId: created.run_id });
      void queryClient.invalidateQueries({ queryKey: ["conversations"] });
      if (created.conversation_id !== conversationId) router.replace(`/chat/${created.conversation_id}`);
      return true;
    } catch (error) {
      toast.error(error instanceof ApiError ? error.message : "Không gửi được tin nhắn.");
      return false;
    } finally {
      setSending(false);
    }
  }

  // Keep the newest content in view while the user is near the bottom.
  const scrollRef = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);
  const lastRun = runIds.at(-1);
  const lastRunState = lastRun ? runs[lastRun] : undefined;
  const contentVersion = `${turns.length}:${lastRunState?.lastSeq ?? 0}:${conversation.dataUpdatedAt}`;
  useEffect(() => {
    const el = scrollRef.current;
    if (el && nearBottom.current) el.scrollTop = el.scrollHeight;
  }, [contentVersion]);
  useEffect(() => {
    nearBottom.current = true;
  }, [conversationId]);

  const title = conversationId ? (conversation.data?.title ?? "Hội thoại") : "Hội thoại mới";
  const notFound = conversation.error instanceof ApiError && conversation.error.status === 404;

  const trace = (
    <TracePanel
      runId={selectedRunId}
      run={selectedRunId ? runs[selectedRunId] : undefined}
      phase={selectedPhase}
      priorMessages={priorMessages}
    />
  );

  return (
    <ChatActionsContext.Provider value={actions}>
      <div className="flex min-h-0 flex-1">
        <aside aria-label="Danh sách hội thoại" className="hidden w-60 shrink-0 border-r bg-muted/40 xl:block">
          <ConversationList activeId={conversationId} />
        </aside>

        <section aria-label="Trò chuyện" className="flex min-w-0 flex-1 flex-col">
          <div className="flex h-12 shrink-0 items-center gap-2 border-b px-4">
            <Button
              variant="ghost"
              size="icon-sm"
              className="xl:hidden"
              aria-label="Danh sách hội thoại"
              aria-expanded={listOpen}
              onClick={() => setListOpen(true)}
            >
              <PanelLeftIcon />
            </Button>
            <h2 className="min-w-0 flex-1 truncate font-medium">{title}</h2>
            <Button
              variant="outline"
              size="sm"
              className="relative xl:hidden"
              aria-expanded={traceOpen}
              aria-label={awaitingApproval ? "Agent trace (đang chờ duyệt)" : "Agent trace"}
              onClick={() => setTraceOpen(true)}
            >
              <ActivityIcon />
              Agent trace
              {awaitingApproval && (
                <span aria-hidden className="absolute -top-1 -right-1 size-2.5 rounded-full bg-primary ring-2 ring-background" />
              )}
            </Button>
          </div>

          <div
            ref={scrollRef}
            onScroll={(event) => {
              const el = event.currentTarget;
              nearBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
            }}
            className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4"
          >
            {notFound ? (
              <p className="mx-auto mt-12 text-muted-foreground">Không tìm thấy hội thoại.</p>
            ) : conversationId && conversation.isPending ? (
              <Loader2Icon className="mx-auto mt-12 size-5 animate-spin text-muted-foreground" aria-label="Đang tải" />
            ) : turns.length === 0 ? (
              <EmptyState role={user.role} disabled={sending || busy} onPick={(text) => void send(text)} />
            ) : (
              <div className="mx-auto flex w-full max-w-[760px] flex-col gap-8 py-6">
                {turns.map((turn) => (
                  <TurnView
                    key={turn.key}
                    turn={turn}
                    run={turn.runId ? runs[turn.runId] : undefined}
                    selected={turn.runId !== null && turn.runId === selectedRunId}
                    onSelect={selectRun}
                  />
                ))}
              </div>
            )}
          </div>

          <div className="shrink-0 px-4 pb-4">
            <div className="mx-auto w-full max-w-[760px]">
              <Composer disabled={busy || notFound} sending={sending} onSend={send} />
            </div>
          </div>
        </section>

        <aside aria-label="Agent trace" className="hidden w-[360px] shrink-0 border-l xl:block">
          {trace}
        </aside>
      </div>

      <Sheet open={listOpen} onOpenChange={setListOpen}>
        <SheetContent side="left" className="w-72 gap-0 p-0 data-[side=left]:w-72">
          <SheetTitle className="sr-only">Danh sách hội thoại</SheetTitle>
          <div className="min-h-0 flex-1 pt-10">
            <ConversationList activeId={conversationId} onNavigate={() => setListOpen(false)} />
          </div>
        </SheetContent>
      </Sheet>
      <Sheet open={traceOpen} onOpenChange={setTraceOpen}>
        <SheetContent
          side="right"
          className="w-full gap-0 p-0 data-[side=right]:w-full data-[side=right]:sm:max-w-[360px]"
        >
          <SheetTitle className="sr-only">Agent trace</SheetTitle>
          <div className="min-h-0 flex-1 pr-10">{trace}</div>
        </SheetContent>
      </Sheet>
      <PageViewerSheet target={viewer} onOpenChange={(next) => !next && setViewer(null)} />
    </ChatActionsContext.Provider>
  );
}
