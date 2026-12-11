"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckIcon, ChevronDownIcon, ExternalLinkIcon, Loader2Icon, PencilIcon, XIcon } from "lucide-react";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";

import { AssistantMarkdown } from "@/components/chat/markdown";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { classifyDiff, type DiffLineKind } from "@/lib/admin/diff";
import { listSkills, patchSkill, reviewSkill } from "@/lib/api/endpoints";
import type { Skill, SkillPatch } from "@/lib/api/types";
import { formatDate, formatNumber } from "@/lib/format";
import { DEPARTMENT_LABELS, departmentLabel, TOOL_LABELS, toolLabel } from "@/lib/labels";
import { cn } from "@/lib/utils";

import { QueryState } from "./common";
import { RunSheet } from "./run-sheet";

const SKILL_STATUS_LABELS: Record<string, string> = {
  draft: "Chờ duyệt",
  approved: "Đang dùng",
  rejected: "Đã loại",
  retired: "Đã thay thế",
};

export function SkillsTab() {
  const [openRun, setOpenRun] = useState<string | null>(null);
  const query = useQuery({ queryKey: ["admin", "skills"], queryFn: listSkills });
  const skills = query.data ?? [];
  const drafts = skills.filter((s) => s.status === "draft");
  const approved = skills.filter((s) => s.status === "approved");
  const archived = skills.filter((s) => s.status === "rejected" || s.status === "retired");

  return (
    <QueryState pending={query.isPending} error={query.error} empty={false} emptyText="">
      <div className="grid gap-8">
        <Section title="Chờ duyệt" count={drafts.length} empty="Không có kỹ năng nào chờ duyệt.">
          {drafts.map((skill) => (
            <SkillCard key={skill.id} skill={skill} onOpenRun={setOpenRun} />
          ))}
        </Section>
        <Section title="Đang dùng" count={approved.length} empty="Chưa có kỹ năng nào được duyệt.">
          {approved.map((skill) => (
            <SkillCard key={skill.id} skill={skill} onOpenRun={setOpenRun} />
          ))}
        </Section>
        {archived.length > 0 && (
          <details className="group">
            <summary className="flex w-fit cursor-pointer items-center gap-1.5 rounded-sm font-semibold select-none">
              <ChevronDownIcon className="size-4 -rotate-90 transition-transform group-open:rotate-0" aria-hidden />
              Đã loại/Đã thay thế ({formatNumber(archived.length)})
            </summary>
            <div className="mt-3 grid gap-4">
              {archived.map((skill) => (
                <SkillCard key={skill.id} skill={skill} onOpenRun={setOpenRun} />
              ))}
            </div>
          </details>
        )}
      </div>
      <RunSheet runId={openRun} onOpenChange={(open) => !open && setOpenRun(null)} />
    </QueryState>
  );
}

export function Section({
  title,
  count,
  empty,
  children,
}: {
  title: string;
  count: number;
  empty: string;
  children: ReactNode;
}) {
  return (
    <section className="grid gap-3">
      <h2 className="font-semibold">
        {title} <span className="font-normal text-muted-foreground">({formatNumber(count)})</span>
      </h2>
      {count === 0 ? <p className="text-muted-foreground">{empty}</p> : <div className="grid gap-4">{children}</div>}
    </section>
  );
}

export function SourceRunButton({ runId, onOpen }: { runId: string | null; onOpen: (runId: string) => void }) {
  if (!runId) return null;
  return (
    <Button variant="link" size="sm" className="h-auto px-0" onClick={() => onOpen(runId)}>
      <ExternalLinkIcon />
      Xem lượt chạy nguồn
    </Button>
  );
}

function SkillCard({ skill, onOpenRun }: { skill: Skill; onOpenRun: (runId: string) => void }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const isDraft = skill.status === "draft";
  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ["admin", "skills"] });
    void queryClient.invalidateQueries({ queryKey: ["admin", "metrics"] });
  };
  const review = useMutation({
    mutationFn: (action: "approve" | "reject") => reviewSkill(skill.id, action),
    onSuccess: (updated, action) => {
      toast.success(
        action === "approve" ? `Đã duyệt kỹ năng “${updated.name}” v${updated.version}` : `Đã từ chối “${updated.name}”`,
      );
      invalidate();
    },
    onError: (error) => toast.error(error.message),
  });

  return (
    <article
      aria-label={`Kỹ năng ${skill.name} v${skill.version}`}
      className={cn("grid gap-4 rounded-lg border p-4", isDraft && "border-primary/50")}
    >
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="grid gap-1">
          <h3 className="flex flex-wrap items-center gap-2 text-base font-semibold">
            {skill.name}
            <Badge variant="outline">
              v{skill.version}
              {skill.parent ? ` — thay thế v${skill.parent.version}` : ""}
            </Badge>
            {!isDraft && <Badge variant="secondary">{SKILL_STATUS_LABELS[skill.status] ?? skill.status}</Badge>}
          </h3>
          <p className="text-xs text-muted-foreground">
            {skill.department_scope ? departmentLabel(skill.department_scope) : "Mọi phòng ban"} · tạo{" "}
            {formatDate(skill.created_at)}
            {skill.status === "approved" &&
              ` · dùng ${formatNumber(skill.usage_count)} lần · thành công ${formatNumber(skill.success_count)}`}
          </p>
        </div>
        {isDraft && !editing && (
          <div className="flex flex-wrap gap-2">
            <Button disabled={review.isPending} onClick={() => review.mutate("approve")}>
              {review.isPending && review.variables === "approve" ? (
                <Loader2Icon className="animate-spin" />
              ) : (
                <CheckIcon />
              )}
              Duyệt
            </Button>
            <Button variant="outline" disabled={review.isPending} onClick={() => review.mutate("reject")}>
              <XIcon />
              Từ chối
            </Button>
            <Button variant="ghost" disabled={review.isPending} onClick={() => setEditing(true)}>
              <PencilIcon />
              Sửa
            </Button>
          </div>
        )}
      </header>

      {editing ? (
        <SkillEditForm
          skill={skill}
          onDone={(saved) => {
            setEditing(false);
            if (saved) invalidate();
          }}
        />
      ) : (
        <>
          <dl className="grid gap-3 sm:grid-cols-2">
            <div className="grid gap-1">
              <dt className="text-xs font-medium text-muted-foreground">Mô tả</dt>
              <dd>{skill.description}</dd>
            </div>
            <div className="grid gap-1">
              <dt className="text-xs font-medium text-muted-foreground">Khi nào dùng</dt>
              <dd>{skill.when_to_use}</dd>
            </div>
            <div className="grid gap-1 sm:col-span-2">
              <dt className="text-xs font-medium text-muted-foreground">Công cụ</dt>
              <dd className="flex flex-wrap gap-1.5">
                {skill.tools.length > 0
                  ? skill.tools.map((tool) => (
                      <code
                        key={tool}
                        title={toolLabel(tool)}
                        className="rounded-md border bg-muted px-1.5 py-0.5 font-mono text-xs"
                      >
                        {tool}
                      </code>
                    ))
                  : "—"}
              </dd>
            </div>
          </dl>
          <div className="grid gap-1">
            <h4 className="text-xs font-medium text-muted-foreground">Các bước</h4>
            <div className="rounded-md bg-muted/50 p-3">
              <AssistantMarkdown text={skill.steps_md} />
            </div>
          </div>
          {skill.diff && skill.parent && (
            <div className="grid gap-1">
              <h4 className="text-xs font-medium text-muted-foreground">
                Thay đổi so với v{skill.parent.version}
              </h4>
              <DiffView diff={skill.diff} />
            </div>
          )}
          <div>
            <SourceRunButton runId={skill.created_from_run} onOpen={onOpenRun} />
          </div>
        </>
      )}
    </article>
  );
}

const DIFF_LINE_CLASS: Record<DiffLineKind, string> = {
  meta: "text-muted-foreground",
  hunk: "bg-muted text-muted-foreground",
  add: "bg-success/12 text-foreground",
  remove: "bg-destructive/12 text-foreground",
  context: "",
};

const DIFF_LINE_LABEL: Partial<Record<DiffLineKind, string>> = { add: "Thêm: ", remove: "Bỏ: " };

function DiffView({ diff }: { diff: string }) {
  const lines = classifyDiff(diff).filter((line) => line.kind !== "meta");
  return (
    <pre className="overflow-x-auto rounded-md border font-mono text-xs leading-relaxed">
      {lines.map((line, index) => (
        <div key={index} className={cn("px-3 whitespace-pre-wrap", DIFF_LINE_CLASS[line.kind])}>
          {DIFF_LINE_LABEL[line.kind] && <span className="sr-only">{DIFF_LINE_LABEL[line.kind]}</span>}
          {line.text || " "}
        </div>
      ))}
    </pre>
  );
}

const ALL_DEPARTMENTS = "__all__";

function SkillEditForm({ skill, onDone }: { skill: Skill; onDone: (saved: boolean) => void }) {
  const ids = { name: useId(), description: useId(), when: useId(), steps: useId(), scope: useId() };
  const [name, setName] = useState(skill.name);
  const [description, setDescription] = useState(skill.description);
  const [whenToUse, setWhenToUse] = useState(skill.when_to_use);
  const [steps, setSteps] = useState(skill.steps_md);
  const [tools, setTools] = useState<string[]>(skill.tools);
  const [scope, setScope] = useState(skill.department_scope ?? ALL_DEPARTMENTS);
  const scopeItems = { [ALL_DEPARTMENTS]: "Mọi phòng ban", ...DEPARTMENT_LABELS };

  const save = useMutation({
    mutationFn: (patch: SkillPatch) => patchSkill(skill.id, patch),
    onSuccess: (updated) => {
      toast.success(`Đã lưu thay đổi của “${updated.name}”`);
      onDone(true);
    },
    onError: (error) => toast.error(error.message),
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const patch: SkillPatch = {};
    if (name.trim() !== skill.name) patch.name = name.trim();
    if (description.trim() !== skill.description) patch.description = description.trim();
    if (whenToUse.trim() !== skill.when_to_use) patch.when_to_use = whenToUse.trim();
    if (steps.trim() !== skill.steps_md) patch.steps_md = steps.trim();
    if ([...tools].sort().join() !== [...skill.tools].sort().join()) patch.tools = tools;
    const nextScope = scope === ALL_DEPARTMENTS ? null : scope;
    if (nextScope !== skill.department_scope) patch.department_scope = nextScope;
    if (Object.keys(patch).length === 0) {
      onDone(false);
      return;
    }
    save.mutate(patch);
  }

  const invalid = !name.trim() || !description.trim() || !whenToUse.trim() || !steps.trim();

  return (
    <form onSubmit={onSubmit} className="grid gap-4" noValidate>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="grid gap-1.5">
          <label htmlFor={ids.name} className="font-medium">
            Tên kỹ năng
          </label>
          <Input id={ids.name} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
        </div>
        <div className="grid gap-1.5">
          <label htmlFor={ids.scope} className="font-medium">
            Phạm vi phòng ban
          </label>
          <Select items={scopeItems} value={scope} onValueChange={(value) => setScope(value ?? ALL_DEPARTMENTS)}>
            <SelectTrigger id={ids.scope} className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {Object.entries(scopeItems).map(([value, label]) => (
                <SelectItem key={value} value={value}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      <div className="grid gap-1.5">
        <label htmlFor={ids.description} className="font-medium">
          Mô tả
        </label>
        <Textarea
          id={ids.description}
          value={description}
          rows={2}
          maxLength={2000}
          onChange={(e) => setDescription(e.target.value)}
        />
      </div>
      <div className="grid gap-1.5">
        <label htmlFor={ids.when} className="font-medium">
          Khi nào dùng
        </label>
        <Textarea
          id={ids.when}
          value={whenToUse}
          rows={2}
          maxLength={2000}
          onChange={(e) => setWhenToUse(e.target.value)}
        />
      </div>
      <div className="grid gap-1.5">
        <label htmlFor={ids.steps} className="font-medium">
          Các bước (Markdown)
        </label>
        <Textarea
          id={ids.steps}
          value={steps}
          rows={8}
          maxLength={8000}
          className="font-mono text-xs"
          onChange={(e) => setSteps(e.target.value)}
        />
      </div>
      <fieldset className="grid gap-2">
        <legend className="mb-1.5 font-medium">Công cụ</legend>
        <div className="grid gap-1.5 sm:grid-cols-2">
          {Object.keys(TOOL_LABELS).map((tool) => (
            <label key={tool} className="flex items-center gap-2">
              <input
                type="checkbox"
                className="size-4 accent-primary"
                checked={tools.includes(tool)}
                onChange={(e) => setTools(e.target.checked ? [...tools, tool] : tools.filter((t) => t !== tool))}
              />
              <code className="font-mono text-xs">{tool}</code>
              <span className="text-xs text-muted-foreground">{toolLabel(tool)}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <div className="flex gap-2">
        <Button type="submit" disabled={invalid || save.isPending}>
          {save.isPending && <Loader2Icon className="animate-spin" />}
          Lưu thay đổi
        </Button>
        <Button type="button" variant="outline" disabled={save.isPending} onClick={() => onDone(false)}>
          Huỷ
        </Button>
      </div>
    </form>
  );
}
