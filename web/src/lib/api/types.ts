import { z } from "zod";

export const roleSchema = z.enum(["engineer", "hr", "admin"]);
export type Role = z.infer<typeof roleSchema>;

export const userSchema = z.object({
  id: z.string(),
  username: z.string(),
  full_name: z.string(),
  role: roleSchema,
  department_code: z.string(),
  project_codes: z.array(z.string()),
  acl_groups: z.array(z.string()),
});
export type User = z.infer<typeof userSchema>;

export const loginResponseSchema = z.object({ token: z.string(), user: userSchema });

export const citationSchema = z.object({
  n: z.number().int(),
  document_id: z.string(),
  title: z.string(),
  page: z.number().int(),
  snippet: z.string().default(""),
});
export type Citation = z.infer<typeof citationSchema>;

export const conversationSummarySchema = z.object({
  id: z.string(),
  title: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type ConversationSummary = z.infer<typeof conversationSummarySchema>;

export const runStatusSchema = z.enum(["running", "awaiting_approval", "completed", "failed", "denied"]);
export type RunStatus = z.infer<typeof runStatusSchema>;

export const messageSchema = z.object({
  id: z.string(),
  role: z.enum(["user", "assistant"]),
  content: z.string(),
  citations: z.array(citationSchema).catch([]),
  run_id: z.string().nullable(),
  run_status: z.string().nullable(),
  feedback: z.enum(["up", "down"]).nullable().optional(),
  created_at: z.string(),
});
export type Message = z.infer<typeof messageSchema>;

export const conversationDetailSchema = z.object({
  id: z.string(),
  title: z.string().nullable(),
  created_at: z.string(),
  messages: z.array(messageSchema),
});
export type ConversationDetail = z.infer<typeof conversationDetailSchema>;

export const runCreatedSchema = z.object({ run_id: z.string(), conversation_id: z.string() });
export type RunCreated = z.infer<typeof runCreatedSchema>;

export const runStatusOutSchema = z.object({ run_id: z.string(), status: z.string() });

export const feedbackOutSchema = z.object({
  id: z.string(),
  run_id: z.string(),
  rating: z.enum(["up", "down"]),
  comment: z.string().nullable(),
});

export const documentStatusSchema = z.enum(["pending", "processing", "ready", "failed"]);

export const documentSchema = z.object({
  id: z.string(),
  title: z.string(),
  project_code: z.string().nullable(),
  doc_type: z.string(),
  acl_group: z.string(),
  page_count: z.number().int(),
  ocr_used: z.boolean(),
  status: z.string(),
  created_at: z.string(),
});
export type DocumentSummary = z.infer<typeof documentSchema>;

export const documentDetailSchema = documentSchema.extend({
  filename: z.string(),
  mime: z.string(),
  error: z.string().nullable(),
});
export type DocumentDetail = z.infer<typeof documentDetailSchema>;

export const pageSchema = z.object({
  page_no: z.number().int(),
  text: z.string(),
  ocr_confidence: z.number().nullable(),
});
export type DocumentPage = z.infer<typeof pageSchema>;
