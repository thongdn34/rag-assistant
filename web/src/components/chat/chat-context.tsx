"use client";

import { createContext, useContext } from "react";

import type { Citation } from "@/lib/api/types";

export type Decision = { approve: boolean; pending: boolean };

export type ChatActions = {
  openCitation: (citation: Citation) => void;
  decide: (runId: string, approvalId: string, approve: boolean, comment?: string) => void;
  /** Local approval decisions by `approval_id` (until `approval.resolved` arrives). */
  decisions: Record<string, Decision>;
};

export const ChatActionsContext = createContext<ChatActions | null>(null);

export function useChatActions(): ChatActions {
  const value = useContext(ChatActionsContext);
  if (!value) throw new Error("useChatActions must be used inside the chat workspace");
  return value;
}
