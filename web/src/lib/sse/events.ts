import { z } from "zod";

import { citationSchema } from "@/lib/api/types";

/** SSE payload schemas (SPEC §7). Unknown event types are tolerated (ignored by the reducer). */
const args = z.record(z.string(), z.unknown()).catch({});

export const eventSchemas = {
  "run.started": z.object({ run_id: z.string() }),
  "context.loaded": z.object({
    history_messages: z.number().int().nullish().catch(null),
    skills: z.array(z.object({ id: z.string(), name: z.string() })).catch([]),
    experiences: z.array(z.object({ id: z.string(), lesson: z.string() })).catch([]),
  }),
  "step.started": z.object({ step: z.number().int(), kind: z.string() }),
  "tool.call": z.object({ step: z.number().int(), tool: z.string(), args }),
  "tool.result": z.object({
    step: z.number().int(),
    tool: z.string(),
    ok: z.boolean(),
    summary: z.string().nullable().catch(null),
    ms: z.number().nullish().catch(null),
  }),
  "tool.denied": z.object({
    step: z.number().int(),
    tool: z.string(),
    reason: z.string().catch(""),
    ms: z.number().nullish().catch(null),
  }),
  "approval.required": z.object({
    step: z.number().int(),
    approval_id: z.string(),
    tool: z.string(),
    args,
    summary: z.string().nullable().catch(null),
  }),
  "approval.resolved": z.object({
    step: z.number().int().nullable().catch(null),
    approval_id: z.string(),
    tool: z.string().nullable().catch(null),
    approve: z.boolean(),
    comment: z.string().nullable().catch(null),
  }),
  "message.delta": z.object({ step: z.number().int(), text: z.string() }),
  "message.final": z.object({
    message_id: z.string(),
    text: z.string(),
    citations: z.array(citationSchema).catch([]),
  }),
  "run.completed": z.object({
    steps: z.number().catch(0),
    tokens_in: z.number().catch(0),
    tokens_out: z.number().catch(0),
    cost_usd: z.number().catch(0),
    latency_ms: z.number().catch(0),
  }),
  "run.failed": z.object({ error: z.string().catch("Lượt chạy thất bại.") }),
  "learning.proposed": z.object({
    kind: z.string(),
    id: z.string(),
    name: z.string(),
    version: z.number().nullable().optional(),
  }),
} as const;

export type EventType = keyof typeof eventSchemas;
export type EventData<T extends EventType> = z.infer<(typeof eventSchemas)[T]>;

export type KnownRunEvent = {
  [T in EventType]: { seq: number | null; type: T; data: EventData<T>; receivedAt?: number };
}[EventType];

/** A parsed SSE event; `type: null` = unknown type or invalid payload (kept only to advance `seq`). */
export type RunEvent = KnownRunEvent | { seq: number | null; type: null; data: unknown; receivedAt?: number };

export const TERMINAL_EVENTS: ReadonlySet<string> = new Set(["run.completed", "run.failed"]);

function isEventType(type: string): type is EventType {
  return Object.hasOwn(eventSchemas, type);
}

/** Validate one raw SSE message (`event`, `id`, JSON `data`). */
export function parseRunEvent(raw: { event?: string; id?: string; data: string }, receivedAt?: number): RunEvent {
  const seq = raw.id !== undefined && /^\d+$/.test(raw.id) ? Number(raw.id) : null;
  let data: unknown;
  try {
    data = JSON.parse(raw.data);
  } catch {
    return { seq, type: null, data: raw.data, receivedAt };
  }
  const type = raw.event ?? "";
  if (!isEventType(type)) return { seq, type: null, data, receivedAt };
  const parsed = eventSchemas[type].safeParse(data);
  if (!parsed.success) return { seq, type: null, data, receivedAt };
  return { seq, type, data: parsed.data, receivedAt } as KnownRunEvent;
}
