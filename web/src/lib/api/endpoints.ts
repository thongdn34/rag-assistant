import { z } from "zod";

import { apiFetch, apiJson } from "./client";
import {
  adminRunDetailSchema,
  adminRunsPageSchema,
  auditPageSchema,
  costsSchema,
  erpRunsPageSchema,
  experienceSchema,
  extractionResultSchema,
  metricsSchema,
  saveRecordOutSchema,
  skillSchema,
  type AcceptanceRecordDraft,
  type ExperiencePatch,
  type SkillPatch,
  conversationDetailSchema,
  conversationSummarySchema,
  documentDetailSchema,
  documentSchema,
  feedbackOutSchema,
  loginResponseSchema,
  logoutResponseSchema,
  userSchema,
  meetingDetailSchema,
  meetingSchema,
  demoConfigSchema,
  pageSchema,
  runCreatedSchema,
  runStatusOutSchema,
} from "./types";

export const getDemoConfig = () => apiJson("/auth/demo-config", demoConfigSchema);

export const demoLogin = (username: string, password?: string) =>
  apiJson("/auth/demo-login", loginResponseSchema, {
    json: password ? { username, password } : { username },
  });

/** The signed-in user (SSO reads it at start-up; the demo login response already carries it). */
export const getMe = () => apiJson("/me", userSchema);

/** SSO only: ends the server session and returns where to end the identity provider's. */
export const ssoLogout = () => apiJson("/auth/logout", logoutResponseSchema, { method: "POST" });

export const listConversations = () => apiJson("/conversations", z.array(conversationSummarySchema));

export const getConversation = (id: string) =>
  apiJson(`/conversations/${encodeURIComponent(id)}`, conversationDetailSchema);

export const createRun = (message: string, conversationId?: string) =>
  apiJson("/chat/runs", runCreatedSchema, {
    json: conversationId ? { conversation_id: conversationId, message } : { message },
  });

export const decideApproval = (runId: string, approvalId: string, approve: boolean, comment?: string) =>
  apiJson(`/chat/runs/${encodeURIComponent(runId)}/approval`, runStatusOutSchema, {
    json: { approval_id: approvalId, approve, ...(comment ? { comment } : {}) },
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

// --- extraction --------------------------------------------------------------------------------

export function extractAcceptanceRecord(file: File, projectCode?: string, signal?: AbortSignal) {
  const form = new FormData();
  form.append("file", file);
  if (projectCode) form.append("project_code", projectCode);
  return apiJson("/extract/acceptance-record", extractionResultSchema, { method: "POST", form, signal });
}

/** Save a reviewed record (complete `AcceptanceRecord`: `inspection_date` set). */
export const saveAcceptanceRecord = (documentId: string, record: AcceptanceRecordDraft & { inspection_date: string }) =>
  apiJson(`/extract/acceptance-record/${encodeURIComponent(documentId)}/save`, saveRecordOutSchema, {
    json: { record },
  });

// --- meetings ----------------------------------------------------------------------------------

export const listMeetings = () => apiJson("/meetings", z.array(meetingSchema));

export const getMeeting = (id: string) => apiJson(`/meetings/${encodeURIComponent(id)}`, meetingDetailSchema);

export type MeetingUpload = { file: File; projectCode: string; title?: string; meetingDate?: string };

export function uploadMeeting(input: MeetingUpload) {
  const form = new FormData();
  form.append("file", input.file);
  form.append("project_code", input.projectCode);
  if (input.title?.trim()) form.append("title", input.title.trim());
  if (input.meetingDate) form.append("meeting_date", input.meetingDate);
  return apiJson("/meetings", meetingSchema, { method: "POST", form });
}

// --- admin -------------------------------------------------------------------------------------

/** Query string from defined, non-empty params. */
function qs(params: Record<string, string | number | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export type RunFilters = { user?: string; status?: string; page?: number; pageSize?: number };

export const listAdminRuns = ({ user, status, page = 1, pageSize = 20 }: RunFilters) =>
  apiJson(`/admin/runs${qs({ user, status, page, page_size: pageSize })}`, adminRunsPageSchema);

export const getAdminRun = (id: string) =>
  apiJson(`/admin/runs/${encodeURIComponent(id)}`, adminRunDetailSchema);

export const listErpRuns = ({ page = 1, pageSize = 20 }: { page?: number; pageSize?: number }) =>
  apiJson(`/admin/erp-runs${qs({ page, page_size: pageSize })}`, erpRunsPageSchema);

/** Screenshot of a browser agent run as a Blob (needs the Bearer header). */
export async function getErpScreenshot(id: string, signal?: AbortSignal): Promise<Blob> {
  const response = await apiFetch(`/admin/erp-runs/${encodeURIComponent(id)}/screenshot`, { signal });
  return response.blob();
}

export type AuditFilters = { event?: string; user?: string; tool?: string; page?: number; pageSize?: number };

export const listAudit = ({ event, user, tool, page = 1, pageSize = 20 }: AuditFilters) =>
  apiJson(`/admin/audit${qs({ event, user, tool, page, page_size: pageSize })}`, auditPageSchema);

export const listSkills = () => apiJson("/admin/skills", z.array(skillSchema));

export const patchSkill = (id: string, patch: SkillPatch) =>
  apiJson(`/admin/skills/${encodeURIComponent(id)}`, skillSchema, { method: "PATCH", json: patch });

export const reviewSkill = (id: string, action: "approve" | "reject") =>
  apiJson(`/admin/skills/${encodeURIComponent(id)}/${action}`, skillSchema, { method: "POST" });

export const listExperiences = () => apiJson("/admin/experiences", z.array(experienceSchema));

export const patchExperience = (id: string, patch: ExperiencePatch) =>
  apiJson(`/admin/experiences/${encodeURIComponent(id)}`, experienceSchema, { method: "PATCH", json: patch });

export const reviewExperience = (id: string, action: "approve" | "reject") =>
  apiJson(`/admin/experiences/${encodeURIComponent(id)}/${action}`, experienceSchema, { method: "POST" });

export const getCostsByDepartment = (month?: string) =>
  apiJson(`/admin/costs${qs({ group_by: "department", month })}`, costsSchema);

export const getMetrics = (month?: string) => apiJson(`/admin/metrics${qs({ month })}`, metricsSchema);
