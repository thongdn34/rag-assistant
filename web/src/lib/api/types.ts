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

export const logoutResponseSchema = z.object({ logout_url: z.url() });

export const demoConfigSchema = z.object({
  public_demo: z.boolean(),
  admin_login: z.enum(["open", "password", "disabled"]),
});
export type DemoConfig = z.infer<typeof demoConfigSchema>;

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
  error: z.string().nullable().catch(null),
  created_at: z.string(),
});
export type DocumentSummary = z.infer<typeof documentSchema>;

export const documentDetailSchema = documentSchema.extend({
  filename: z.string(),
  mime: z.string(),
});
export type DocumentDetail = z.infer<typeof documentDetailSchema>;

export const pageSchema = z.object({
  page_no: z.number().int(),
  text: z.string(),
  ocr_confidence: z.number().nullable(),
});
export type DocumentPage = z.infer<typeof pageSchema>;

// --- extraction (SPEC §7 /extract) ---------------------------------------------------------------

export const acceptanceResultSchema = z.enum(["dat", "khong_dat", "dat_co_dieu_kien"]);
export type AcceptanceResult = z.infer<typeof acceptanceResultSchema>;

export const participantSchema = z.object({ name: z.string(), organization: z.string(), role: z.string() });
export type Participant = z.infer<typeof participantSchema>;

/** `AcceptanceRecordDraft`: an extracted record; `inspection_date` is null when unreadable. */
export const acceptanceRecordDraftSchema = z.object({
  record_no: z.string(),
  project_code: z.string(),
  project_name: z.string(),
  work_item: z.string(),
  location: z.string(),
  inspection_date: z.string().nullable(),
  participants: z.array(participantSchema),
  standards: z.array(z.string()),
  result: acceptanceResultSchema,
  defects: z.array(z.string()),
  next_steps: z.string().nullable(),
});
export type AcceptanceRecordDraft = z.infer<typeof acceptanceRecordDraftSchema>;

export const extractionResultSchema = z.object({
  document_id: z.string(),
  record: acceptanceRecordDraftSchema,
  confidences: z.record(z.string(), z.number()).catch({}),
  warnings: z.array(z.string()).catch([]),
});
export type ExtractionResult = z.infer<typeof extractionResultSchema>;

export const saveRecordOutSchema = z.object({
  id: z.string(),
  project_code: z.string(),
  document_id: z.string(),
  created: z.boolean(),
});

// --- admin (SPEC §7 /admin) ----------------------------------------------------------------------

const pageOf = <T extends z.ZodType>(item: T) =>
  z.object({ items: z.array(item), total: z.number().int(), page: z.number().int(), page_size: z.number().int() });

export const skillRefSchema = z.object({ id: z.string(), name: z.string(), version: z.number().int(), status: z.string() });
export type SkillRef = z.infer<typeof skillRefSchema>;

export const adminRunSchema = z.object({
  id: z.string(),
  user_id: z.string(),
  username: z.string(),
  user_full_name: z.string(),
  conversation_id: z.string().nullable(),
  conversation_title: z.string().nullable(),
  status: z.string(),
  steps: z.number().int(),
  tokens_in: z.number().int(),
  tokens_out: z.number().int(),
  cost_usd: z.number(),
  latency_ms: z.number().nullable(),
  skills_used: z.array(skillRefSchema).catch([]),
  task_type: z.string().nullable(),
  created_at: z.string(),
});
export type AdminRun = z.infer<typeof adminRunSchema>;
export const adminRunsPageSchema = pageOf(adminRunSchema);

export const erpRunSchema = z.object({
  id: z.string(),
  run_id: z.string().nullable(),
  username: z.string().nullable(),
  user_full_name: z.string().nullable(),
  kind: z.string(),
  action: z.string(),
  status: z.string(),
  entry: z.record(z.string(), z.unknown()),
  reference: z.string().nullable(),
  error: z.string().nullable(),
  steps: z.array(z.object({ name: z.string(), ok: z.boolean(), detail: z.string() })),
  blocked: z.array(z.object({ method: z.string(), url: z.string(), reason: z.string() })),
  approval_id: z.string().nullable(),
  has_screenshot: z.boolean(),
  created_at: z.string(),
  finished_at: z.string().nullable(),
});
export type ErpRun = z.infer<typeof erpRunSchema>;
export const erpRunsPageSchema = pageOf(erpRunSchema);

export const runEventRecordSchema = z.object({
  seq: z.number().int(),
  type: z.string(),
  data: z.record(z.string(), z.unknown()),
  created_at: z.string(),
});
export type RunEventRecord = z.infer<typeof runEventRecordSchema>;

export const adminRunDetailSchema = adminRunSchema.extend({ events: z.array(runEventRecordSchema) });
export type AdminRunDetail = z.infer<typeof adminRunDetailSchema>;

export const auditRowSchema = z.object({
  id: z.string(),
  ts: z.string(),
  source: z.string(),
  user_id: z.string().nullable(),
  username: z.string().nullable(),
  role: z.string().nullable(),
  run_id: z.string().nullable(),
  event: z.string(),
  tool: z.string().nullable(),
  args_redacted: z.unknown(),
  result_hash: z.string().nullable(),
  detail: z.string().nullable(),
});
export type AuditRow = z.infer<typeof auditRowSchema>;
export const auditPageSchema = pageOf(auditRowSchema);

export const skillSchema = z.object({
  id: z.string(),
  name: z.string(),
  description: z.string(),
  when_to_use: z.string(),
  steps_md: z.string(),
  tools: z.array(z.string()),
  department_scope: z.string().nullable(),
  status: z.string(),
  version: z.number().int(),
  parent: skillRefSchema.nullable(),
  diff: z.string().nullable(),
  usage_count: z.number().int(),
  success_count: z.number().int(),
  created_from_run: z.string().nullable(),
  approved_by: z.string().nullable(),
  created_at: z.string(),
});
export type Skill = z.infer<typeof skillSchema>;

export type SkillPatch = Partial<Pick<Skill, "name" | "description" | "when_to_use" | "steps_md" | "tools">> & {
  department_scope?: string | null;
};

export const experienceSchema = z.object({
  id: z.string(),
  trigger: z.string(),
  lesson: z.string(),
  polarity: z.enum(["do", "avoid"]),
  status: z.string(),
  source_run: z.string().nullable(),
  created_at: z.string(),
});
export type Experience = z.infer<typeof experienceSchema>;

export type ExperiencePatch = Partial<Pick<Experience, "trigger" | "lesson" | "polarity">>;

export const costRowSchema = z.object({
  key: z.string(),
  label: z.string(),
  runs: z.number().int(),
  tokens_in: z.number().int(),
  tokens_out: z.number().int(),
  tokens: z.number().int(),
  cost_usd: z.number(),
  budget_tokens: z.number().int().nullable().optional(),
  budget_used_pct: z.number().nullable().optional(),
});
export type CostRow = z.infer<typeof costRowSchema>;

export const costsSchema = z.object({
  month: z.string(),
  group_by: z.enum(["department", "day"]),
  rows: z.array(costRowSchema),
  total_runs: z.number().int(),
  total_tokens: z.number().int(),
  total_cost_usd: z.number(),
});
export type Costs = z.infer<typeof costsSchema>;

export const taskTypeMetricsSchema = z.object({
  task_type: z.string(),
  runs_with_skill: z.number().int(),
  avg_steps_with_skill: z.number().nullable(),
  avg_cost_usd_with_skill: z.number().nullable(),
  runs_without_skill: z.number().int(),
  avg_steps_without_skill: z.number().nullable(),
  avg_cost_usd_without_skill: z.number().nullable(),
});
export type TaskTypeMetrics = z.infer<typeof taskTypeMetricsSchema>;

export const metricsSchema = z.object({
  month: z.string().nullable(),
  runs: z.number().int(),
  completed_runs: z.number().int(),
  avg_steps: z.number().nullable(),
  avg_cost_usd: z.number().nullable(),
  avg_latency_ms: z.number().nullable(),
  approvals_approved: z.number().int(),
  approvals_rejected: z.number().int(),
  approval_rate: z.number().nullable(),
  skills: z.record(z.string(), z.number()).catch({}),
  experiences: z.record(z.string(), z.number()).catch({}),
  task_types: z.array(taskTypeMetricsSchema),
});
export type Metrics = z.infer<typeof metricsSchema>;

// --- meetings ----------------------------------------------------------------------------------

export const meetingSchema = z.object({
  id: z.string(),
  project_code: z.string(),
  title: z.string(),
  meeting_date: z.string(),
  status: z.enum(["processing", "ready", "failed"]),
  error: z.string().nullable(),
  duration_s: z.number().nullable(),
  transcriber: z.enum(["mock", "whisper"]).nullable(),
  decision_count: z.number().int(),
  action_count: z.number().int(),
  created_at: z.string(),
});
export type Meeting = z.infer<typeof meetingSchema>;

export const actionItemSchema = z.object({
  task: z.string(),
  owner: z.string(),
  employee: z.object({ code: z.string(), full_name: z.string(), title: z.string() }).nullable(),
  due_text: z.string(),
  due_date: z.string().nullable(),
  rfis: z.array(
    z.object({ number: z.number().int(), title: z.string(), status: z.string(), match: z.enum(["number", "title"]) }),
  ),
  at: z.number().nullable(),
  notes: z.array(z.string()),
});
export type ActionItem = z.infer<typeof actionItemSchema>;

export const meetingDetailSchema = meetingSchema.extend({
  transcript: z.array(z.object({ start: z.number(), end: z.number(), text: z.string() })),
  minutes: z
    .object({
      summary: z.string(),
      decisions: z.array(z.object({ text: z.string(), at: z.number().nullable() })),
      action_items: z.array(actionItemSchema),
      warnings: z.array(z.string()),
    })
    .nullable(),
});
export type MeetingDetail = z.infer<typeof meetingDetailSchema>;
