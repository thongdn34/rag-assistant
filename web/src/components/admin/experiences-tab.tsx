"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckIcon, ChevronDownIcon, Loader2Icon, PencilIcon, XIcon } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { listExperiences, patchExperience, reviewExperience } from "@/lib/api/endpoints";
import type { Experience, ExperiencePatch } from "@/lib/api/types";
import { formatDate, formatNumber } from "@/lib/format";
import { cn } from "@/lib/utils";

import { QueryState } from "./common";
import { RunSheet } from "./run-sheet";
import { Section, SourceRunButton } from "./skills-tab";

const POLARITY_LABELS: Record<Experience["polarity"], string> = { do: "Nên làm", avoid: "Tránh" };

export function ExperiencesTab() {
  const [openRun, setOpenRun] = useState<string | null>(null);
  const query = useQuery({ queryKey: ["admin", "experiences"], queryFn: listExperiences });
  const items = query.data ?? [];
  const drafts = items.filter((e) => e.status === "draft");
  const approved = items.filter((e) => e.status === "approved");
  const archived = items.filter((e) => e.status !== "draft" && e.status !== "approved");

  return (
    <QueryState pending={query.isPending} error={query.error} empty={false} emptyText="">
      <div className="grid gap-8">
        <Section title="Chờ duyệt" count={drafts.length} empty="Không có kinh nghiệm nào chờ duyệt.">
          {drafts.map((item) => (
            <ExperienceCard key={item.id} item={item} onOpenRun={setOpenRun} />
          ))}
        </Section>
        <Section title="Đang dùng" count={approved.length} empty="Chưa có kinh nghiệm nào được duyệt.">
          {approved.map((item) => (
            <ExperienceCard key={item.id} item={item} onOpenRun={setOpenRun} />
          ))}
        </Section>
        {archived.length > 0 && (
          <details className="group">
            <summary className="flex w-fit cursor-pointer items-center gap-1.5 rounded-sm font-semibold select-none">
              <ChevronDownIcon className="size-4 -rotate-90 transition-transform group-open:rotate-0" aria-hidden />
              Đã loại ({formatNumber(archived.length)})
            </summary>
            <div className="mt-3 grid gap-4">
              {archived.map((item) => (
                <ExperienceCard key={item.id} item={item} onOpenRun={setOpenRun} />
              ))}
            </div>
          </details>
        )}
      </div>
      <RunSheet runId={openRun} onOpenChange={(open) => !open && setOpenRun(null)} />
    </QueryState>
  );
}

function ExperienceCard({ item, onOpenRun }: { item: Experience; onOpenRun: (runId: string) => void }) {
  const queryClient = useQueryClient();
  const [editing, setEditing] = useState(false);
  const isDraft = item.status === "draft";
  const invalidate = () => void queryClient.invalidateQueries({ queryKey: ["admin", "experiences"] });
  const review = useMutation({
    mutationFn: (action: "approve" | "reject") => reviewExperience(item.id, action),
    onSuccess: (_, action) => {
      toast.success(action === "approve" ? "Đã duyệt kinh nghiệm" : "Đã từ chối kinh nghiệm");
      invalidate();
    },
    onError: (error) => toast.error(error.message),
  });

  return (
    <article className={cn("grid gap-3 rounded-lg border p-4", isDraft && "border-primary/50")}>
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          <Badge
            variant="outline"
            className={item.polarity === "do" ? "border-success/40 text-success" : "border-destructive/40 text-destructive"}
          >
            {POLARITY_LABELS[item.polarity]}
          </Badge>
          <span className="text-xs text-muted-foreground">tạo {formatDate(item.created_at)}</span>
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
        <ExperienceEditForm
          item={item}
          onDone={(saved) => {
            setEditing(false);
            if (saved) invalidate();
          }}
        />
      ) : (
        <dl className="grid gap-3">
          <div className="grid gap-1">
            <dt className="text-xs font-medium text-muted-foreground">Tình huống</dt>
            <dd>{item.trigger}</dd>
          </div>
          <div className="grid gap-1">
            <dt className="text-xs font-medium text-muted-foreground">Bài học</dt>
            <dd>{item.lesson}</dd>
          </div>
        </dl>
      )}
      <div>
        <SourceRunButton runId={item.source_run} onOpen={onOpenRun} />
      </div>
    </article>
  );
}

function ExperienceEditForm({ item, onDone }: { item: Experience; onDone: (saved: boolean) => void }) {
  const ids = { trigger: useId(), lesson: useId(), polarity: useId() };
  const [trigger, setTrigger] = useState(item.trigger);
  const [lesson, setLesson] = useState(item.lesson);
  const [polarity, setPolarity] = useState<Experience["polarity"]>(item.polarity);
  const save = useMutation({
    mutationFn: (patch: ExperiencePatch) => patchExperience(item.id, patch),
    onSuccess: () => {
      toast.success("Đã lưu kinh nghiệm");
      onDone(true);
    },
    onError: (error) => toast.error(error.message),
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const patch: ExperiencePatch = {};
    if (trigger.trim() !== item.trigger) patch.trigger = trigger.trim();
    if (lesson.trim() !== item.lesson) patch.lesson = lesson.trim();
    if (polarity !== item.polarity) patch.polarity = polarity;
    if (Object.keys(patch).length === 0) return onDone(false);
    save.mutate(patch);
  }

  return (
    <form onSubmit={onSubmit} className="grid gap-4" noValidate>
      <div className="grid gap-1.5">
        <label htmlFor={ids.trigger} className="font-medium">
          Tình huống
        </label>
        <Textarea id={ids.trigger} value={trigger} rows={2} maxLength={1000} onChange={(e) => setTrigger(e.target.value)} />
      </div>
      <div className="grid gap-1.5">
        <label htmlFor={ids.lesson} className="font-medium">
          Bài học
        </label>
        <Textarea id={ids.lesson} value={lesson} rows={3} maxLength={2000} onChange={(e) => setLesson(e.target.value)} />
      </div>
      <div className="grid gap-1.5">
        <label htmlFor={ids.polarity} className="font-medium">
          Loại
        </label>
        <Select
          items={POLARITY_LABELS}
          value={polarity}
          onValueChange={(value) => value && setPolarity(value as Experience["polarity"])}
        >
          <SelectTrigger id={ids.polarity} className="w-44">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {Object.entries(POLARITY_LABELS).map(([value, label]) => (
              <SelectItem key={value} value={value}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="flex gap-2">
        <Button type="submit" disabled={!trigger.trim() || !lesson.trim() || save.isPending}>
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
