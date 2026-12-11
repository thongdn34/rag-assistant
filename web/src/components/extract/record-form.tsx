"use client";

import { PlusIcon, Trash2Icon, XIcon } from "lucide-react";
import { useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { AcceptanceResult } from "@/lib/api/types";
import { confidenceState, RESULT_LABELS, type FormErrors, type RecordForm } from "@/lib/extract/form";
import { cn } from "@/lib/utils";

/** DOM id of a form field by its dotted path (used to focus the first invalid field). */
export const fieldId = (path: string) => `extract-${path.replace(/\./g, "-")}`;

/** Amber outline of a low-confidence control. */
const REVIEW_CONTROL = "border-primary ring-1 ring-primary/40";

type Props = {
  form: RecordForm;
  onChange: (next: RecordForm) => void;
  confidences: Record<string, number>;
  errors: FormErrors;
  projectCodes: string[];
  readOnly?: boolean;
};

export function RecordFormFields({ form, onChange, confidences, errors, projectCodes, readOnly = false }: Props) {
  const set = <K extends keyof RecordForm>(key: K, value: RecordForm[K]) => onChange({ ...form, [key]: value });
  const review = (key: keyof RecordForm) => confidenceState(confidences[key]);
  const projectItems = Object.fromEntries(
    [...new Set([...projectCodes, form.project_code].filter(Boolean))].map((code) => [code, code]),
  );

  const text = (key: "record_no" | "project_name" | "work_item" | "location", label: string) => (
    <Field label={label} path={key} hint={review(key).hint} error={errors[key]}>
      {(describedBy) => (
        <Input
          id={fieldId(key)}
          value={form[key]}
          readOnly={readOnly}
          aria-invalid={errors[key] ? true : undefined}
          aria-describedby={describedBy}
          className={cn(review(key).review && REVIEW_CONTROL)}
          onChange={(event) => set(key, event.target.value)}
        />
      )}
    </Field>
  );

  return (
    <fieldset disabled={readOnly} className="grid min-w-0 gap-4">
      <legend className="sr-only">Thông tin biên bản</legend>
      <div className="grid gap-4 sm:grid-cols-2">
        {text("record_no", "Số biên bản")}
        <Field label="Dự án" path="project_code" hint={review("project_code").hint} error={errors.project_code}>
          {(describedBy) => (
            <Select
              items={projectItems}
              value={form.project_code || null}
              onValueChange={(value) => set("project_code", value ?? "")}
              disabled={readOnly}
            >
              <SelectTrigger
                id={fieldId("project_code")}
                className={cn("w-full", review("project_code").review && REVIEW_CONTROL)}
                aria-invalid={errors.project_code ? true : undefined}
                aria-describedby={describedBy}
              >
                <SelectValue placeholder="Chọn dự án" />
              </SelectTrigger>
              <SelectContent>
                {Object.keys(projectItems).map((code) => (
                  <SelectItem key={code} value={code}>
                    {code}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          )}
        </Field>
      </div>
      {text("project_name", "Tên dự án")}
      {text("work_item", "Hạng mục")}
      <div className="grid gap-4 sm:grid-cols-2">
        {text("location", "Vị trí")}
        <Field
          label="Ngày nghiệm thu"
          path="inspection_date"
          hint={review("inspection_date").hint}
          error={errors.inspection_date}
        >
          {(describedBy) => (
            <Input
              id={fieldId("inspection_date")}
              type="date"
              value={form.inspection_date}
              readOnly={readOnly}
              aria-invalid={errors.inspection_date ? true : undefined}
              aria-describedby={describedBy}
              className={cn(review("inspection_date").review && REVIEW_CONTROL)}
              onChange={(event) => set("inspection_date", event.target.value)}
            />
          )}
        </Field>
      </div>

      <GroupField
        label="Thành phần tham gia"
        hint={review("participants").hint}
        error={errors.participants}
        review={review("participants").review}
      >
        {form.participants.length === 0 && <p className="text-muted-foreground">Chưa có thành phần nào.</p>}
        <ul className="grid gap-2">
          {form.participants.map((person, index) => {
            const update = (patch: Partial<typeof person>) =>
              set(
                "participants",
                form.participants.map((p, i) => (i === index ? { ...p, ...patch } : p)),
              );
            const cell = (key: "name" | "organization" | "role", label: string) => {
              const path = `participants.${index}.${key}`;
              return (
                <div className="grid min-w-0 gap-1">
                  <Input
                    id={fieldId(path)}
                    value={person[key]}
                    placeholder={label}
                    aria-label={`${label} — người ${index + 1}`}
                    aria-invalid={errors[path] ? true : undefined}
                    onChange={(event) => update({ [key]: event.target.value })}
                  />
                  {errors[path] && <p className="text-xs text-destructive">{errors[path]}</p>}
                </div>
              );
            };
            return (
              <li key={index} className="grid grid-cols-[1fr_auto] items-start gap-2">
                <div className="grid gap-2 sm:grid-cols-3">
                  {cell("name", "Họ tên")}
                  {cell("organization", "Đơn vị")}
                  {cell("role", "Vai trò")}
                </div>
                {!readOnly && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Xoá người ${index + 1}`}
                    onClick={() =>
                      set(
                        "participants",
                        form.participants.filter((_, i) => i !== index),
                      )
                    }
                  >
                    <Trash2Icon />
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
        {!readOnly && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="w-fit"
            onClick={() => set("participants", [...form.participants, { name: "", organization: "", role: "" }])}
          >
            <PlusIcon />
            Thêm người
          </Button>
        )}
      </GroupField>

      <GroupField
        label="Căn cứ nghiệm thu"
        hint={review("standards").hint}
        error={errors.standards}
        review={review("standards").review}
      >
        <TagList
          values={form.standards}
          readOnly={readOnly}
          onChange={(values) => set("standards", values)}
          addLabel="Thêm căn cứ"
          placeholder="VD: TCVN 4453:1995"
        />
      </GroupField>

      <Field label="Kết quả" path="result" hint={review("result").hint} error={errors.result}>
        {(describedBy) => (
          <Select
            items={RESULT_LABELS}
            value={form.result}
            onValueChange={(value) => value && set("result", value as AcceptanceResult)}
            disabled={readOnly}
          >
            <SelectTrigger
              id={fieldId("result")}
              className={cn("w-full sm:w-64", review("result").review && REVIEW_CONTROL)}
              aria-describedby={describedBy}
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {Object.entries(RESULT_LABELS).map(([value, label]) => (
                <SelectItem key={value} value={value}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      </Field>

      <GroupField
        label="Tồn tại/khiếm khuyết"
        hint={review("defects").hint}
        error={errors.defects}
        review={review("defects").review}
      >
        {form.defects.length === 0 && <p className="text-muted-foreground">Không có tồn tại.</p>}
        <ul className="grid gap-2">
          {form.defects.map((defect, index) => {
            const path = `defects.${index}`;
            return (
              <li key={index} className="grid grid-cols-[1fr_auto] items-start gap-2">
                <div className="grid gap-1">
                  <Input
                    id={fieldId(path)}
                    value={defect}
                    aria-label={`Tồn tại ${index + 1}`}
                    aria-invalid={errors[path] ? true : undefined}
                    onChange={(event) =>
                      set(
                        "defects",
                        form.defects.map((d, i) => (i === index ? event.target.value : d)),
                      )
                    }
                  />
                  {errors[path] && <p className="text-xs text-destructive">{errors[path]}</p>}
                </div>
                {!readOnly && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Xoá tồn tại ${index + 1}`}
                    onClick={() =>
                      set(
                        "defects",
                        form.defects.filter((_, i) => i !== index),
                      )
                    }
                  >
                    <Trash2Icon />
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
        {!readOnly && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="w-fit"
            onClick={() => set("defects", [...form.defects, ""])}
          >
            <PlusIcon />
            Thêm tồn tại
          </Button>
        )}
      </GroupField>

      <Field label="Hướng xử lý tiếp theo" path="next_steps" hint={review("next_steps").hint} error={errors.next_steps}>
        {(describedBy) => (
          <Textarea
            id={fieldId("next_steps")}
            value={form.next_steps}
            rows={3}
            readOnly={readOnly}
            aria-describedby={describedBy}
            className={cn(review("next_steps").review && REVIEW_CONTROL)}
            onChange={(event) => set("next_steps", event.target.value)}
          />
        )}
      </Field>
    </fieldset>
  );
}

function Messages({ id, hint, error }: { id: string; hint: string | null; error?: string }) {
  if (!hint && !error) return null;
  return (
    <div id={id} className="grid gap-0.5 text-xs">
      {hint && <p className="font-medium text-warning">{hint}</p>}
      {error && <p className="text-destructive">{error}</p>}
    </div>
  );
}

function Field({
  label,
  path,
  hint,
  error,
  children,
}: {
  label: string;
  path: string;
  hint: string | null;
  error?: string;
  children: (describedBy: string | undefined) => ReactNode;
}) {
  const messagesId = `${fieldId(path)}-messages`;
  return (
    <div className="grid min-w-0 content-start gap-1.5">
      <label htmlFor={fieldId(path)} className="font-medium">
        {label}
      </label>
      {children(hint || error ? messagesId : undefined)}
      <Messages id={messagesId} hint={hint} error={error} />
    </div>
  );
}

/** A labelled group of controls (lists); low confidence outlines the whole group. */
function GroupField({
  label,
  hint,
  error,
  review,
  children,
}: {
  label: string;
  hint: string | null;
  error?: string;
  review: boolean;
  children: ReactNode;
}) {
  return (
    <fieldset
      className={cn("grid min-w-0 gap-2 rounded-lg", review && "border border-primary p-3 ring-1 ring-primary/40")}
    >
      <legend className={cn("font-medium", review ? "px-1" : "mb-1.5")}>{label}</legend>
      {children}
      {(hint || error) && (
        <div className="grid gap-0.5 text-xs">
          {hint && <p className="font-medium text-warning">{hint}</p>}
          {error && <p className="text-destructive">{error}</p>}
        </div>
      )}
    </fieldset>
  );
}

/** Tag-like list: chips with remove buttons plus an input that adds on Enter or "Thêm". */
function TagList({
  values,
  onChange,
  readOnly,
  addLabel,
  placeholder,
}: {
  values: string[];
  onChange: (values: string[]) => void;
  readOnly: boolean;
  addLabel: string;
  placeholder: string;
}) {
  const [draft, setDraft] = useState("");
  const add = () => {
    const value = draft.trim();
    if (!value) return;
    if (!values.includes(value)) onChange([...values, value]);
    setDraft("");
  };
  return (
    <div className="grid gap-2">
      {values.length > 0 ? (
        <ul className="flex flex-wrap gap-1.5">
          {values.map((value, index) => (
            <li
              key={`${value}-${index}`}
              className="inline-flex max-w-full items-center gap-1 rounded-md border bg-muted py-0.5 pr-0.5 pl-2 text-sm"
            >
              <span className="truncate">{value}</span>
              {!readOnly && (
                <button
                  type="button"
                  className="rounded-sm p-0.5 text-muted-foreground hover:bg-background hover:text-foreground"
                  aria-label={`Xoá ${value}`}
                  onClick={() => onChange(values.filter((_, i) => i !== index))}
                >
                  <XIcon className="size-3.5" />
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-muted-foreground">Chưa có căn cứ nào.</p>
      )}
      {!readOnly && (
        <div className="flex gap-2">
          <Input
            value={draft}
            placeholder={placeholder}
            aria-label={addLabel}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                add();
              }
            }}
          />
          <Button type="button" variant="outline" disabled={!draft.trim()} onClick={add}>
            <PlusIcon />
            Thêm
          </Button>
        </div>
      )}
    </div>
  );
}
