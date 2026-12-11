import type { Message, RunStatus } from "@/lib/api/types";
import { isActivePhase, type RunPhase } from "@/lib/sse/reducer";

/** A user message and the assistant run answering it. */
export type Turn = {
  key: string;
  runId: string | null;
  userText: string;
  /** Stored assistant message (authoritative once the run completed). */
  assistant: Message | null;
  /** Run status from the conversation API (`null` for locally pending turns). */
  runStatus: string | null;
};

export type PendingTurn = { conversationId: string; runId: string; content: string };

/** Pair stored messages into turns (by `run_id`), then append local turns not yet persisted/fetched. */
export function buildTurns(messages: readonly Message[], pending: readonly PendingTurn[]): Turn[] {
  const turns: Turn[] = [];
  const byRun = new Map<string, Turn>();
  for (const message of messages) {
    if (message.role === "user") {
      const turn: Turn = {
        key: message.id,
        runId: message.run_id,
        userText: message.content,
        assistant: null,
        runStatus: message.run_status,
      };
      turns.push(turn);
      if (message.run_id) byRun.set(message.run_id, turn);
      continue;
    }
    const owner = (message.run_id && byRun.get(message.run_id)) || turns.at(-1);
    if (owner && !owner.assistant) {
      owner.assistant = message;
      owner.runStatus = message.run_status ?? owner.runStatus;
    } else {
      turns.push({ key: message.id, runId: message.run_id, userText: "", assistant: message, runStatus: message.run_status });
    }
  }
  for (const local of pending) {
    if (byRun.has(local.runId)) continue;
    turns.push({ key: local.runId, runId: local.runId, userText: local.content, assistant: null, runStatus: "running" });
  }
  return turns;
}

/** Phase of a turn's run: the live SSE view when loaded, else the stored status. */
export function turnPhase(statePhase: RunPhase | undefined, runStatus: string | null): RunPhase {
  if (statePhase && statePhase !== "idle") return statePhase;
  switch (runStatus as RunStatus | null) {
    case "running":
      return "running";
    case "awaiting_approval":
      return "awaiting_approval";
    case "completed":
      return "completed";
    case "failed":
    case "denied":
      return "failed";
    default:
      return "idle";
  }
}

export const isActiveStatus = (runStatus: string | null) => isActivePhase(turnPhase(undefined, runStatus));
