import { z } from "zod";

import { apiFetch, apiJson } from "./client";
import {
  conversationDetailSchema,
  conversationSummarySchema,
  documentDetailSchema,
  documentSchema,
  feedbackOutSchema,
  loginResponseSchema,
  pageSchema,
  runCreatedSchema,
  runStatusOutSchema,
} from "./types";

export const demoLogin = (username: string) =>
  apiJson("/auth/demo-login", loginResponseSchema, { json: { username } });

export const listConversations = () => apiJson("/conversations", z.array(conversationSummarySchema));

export const getConversation = (id: string) =>
  apiJson(`/conversations/${encodeURIComponent(id)}`, conversationDetailSchema);

export const createRun = (message: string, conversationId?: string) =>
  apiJson("/chat/runs", runCreatedSchema, {
    json: conversationId ? { conversation_id: conversationId, message } : { message },
  });

export const decideApproval = (runId: string, approve: boolean, comment?: string) =>
  apiJson(`/chat/runs/${encodeURIComponent(runId)}/approval`, runStatusOutSchema, {
    json: comment ? { approve, comment } : { approve },
  });

export const sendFeedback = (runId: string, rating: "up" | "down", comment?: string) =>
  apiJson(`/runs/${encodeURIComponent(runId)}/feedback`, feedbackOutSchema, {
    json: comment ? { rating, comment } : { rating },
  });

export const listDocuments = () => apiJson("/documents", z.array(documentSchema));

export const getDocument = (id: string) =>
  apiJson(`/documents/${encodeURIComponent(id)}`, documentDetailSchema);

export const getDocumentPage = (id: string, page: number) =>
  apiJson(`/documents/${encodeURIComponent(id)}/pages/${page}`, pageSchema);

/** Page image as a Blob (the endpoint needs the Bearer header, so `<img src>` cannot load it). */
export async function getDocumentPageImage(id: string, page: number, signal?: AbortSignal): Promise<Blob> {
  const response = await apiFetch(`/documents/${encodeURIComponent(id)}/pages/${page}/image`, { signal });
  return response.blob();
}

export type UploadInput = {
  file: File;
  title?: string;
  projectCode?: string;
  docType: string;
  aclGroup: string;
};

export function uploadDocument(input: UploadInput) {
  const form = new FormData();
  form.append("file", input.file);
  form.append("doc_type", input.docType);
  form.append("acl_group", input.aclGroup);
  if (input.title?.trim()) form.append("title", input.title.trim());
  if (input.projectCode) form.append("project_code", input.projectCode);
  return apiJson("/documents", documentDetailSchema, { method: "POST", form });
}
