"use client";

import { useMutation, useQuery } from "@tanstack/react-query";
import { CircleCheckIcon, Loader2Icon, RotateCcwIcon, SaveIcon, TriangleAlertIcon } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";

import { PageImage } from "@/components/common/page-viewer-sheet";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { extractAcceptanceRecord, getDocument, saveAcceptanceRecord } from "@/lib/api/endpoints";
import type { ExtractionResult } from "@/lib/api/types";
import { useSession } from "@/lib/auth/session";
import { draftToForm, validateRecordForm, type FormErrors, type RecordForm } from "@/lib/extract/form";

import { DropZone } from "./drop-zone";
import { fieldId, RecordFormFields } from "./record-form";

type Review = { result: ExtractionResult; fileName: string };

/** Scenario 2: scanned acceptance record → OCR + extraction → review → save to the project (SPEC §9.4). */
export function ExtractPage() {
  const { user } = useSession();
  const projectSelectId = useId();
  const [project, setProject] = useState<string | null>(user.project_codes[0] ?? null);
  const [fileName, setFileName] = useState<string | null>(null);
  const [review, setReview] = useState<Review | null>(null);
  const [form, setForm] = useState<RecordForm | null>(null);
  const [errors, setErrors] = useState<FormErrors>({});
  const [saved, setSaved] = useState(false);
  const canExtract = user.role !== "hr" && user.project_codes.length > 0;

  const extract = useMutation({
    mutationFn: (file: File) => extractAcceptanceRecord(file, project ?? undefined),
    onSuccess: (result, file) => {
      setReview({ result, fileName: file.name });
      setForm(draftToForm(result.record));
      setErrors({});
      setSaved(false);
    },
    onError: (error) => toast.error(error.message),
  });

  const save = useMutation({
    mutationFn: ({ documentId, record }: { documentId: string; record: Parameters<typeof saveAcceptanceRecord>[1] }) =>
      saveAcceptanceRecord(documentId, record),
    onSuccess: (out, { record }) => {
      setSaved(true);
      toast.success(`Đã lưu biên bản ${record.record_no} vào dự án ${out.project_code}`);
    },
    onError: (error) => toast.error(error.message),
  });

  function reset() {
    extract.reset();
    save.reset();
    setReview(null);
    setForm(null);
    setErrors({});
    setSaved(false);
    setFileName(null);
  }

  function onSave() {
    if (!review || !form) return;
    const checked = validateRecordForm(form);
    if (!checked.ok) {
      setErrors(checked.errors);
      toast.error("Vui lòng kiểm tra lại các trường được đánh dấu.");
      const first = Object.keys(checked.errors)[0];
      if (first) document.getElementById(fieldId(first))?.focus();
      return;
    }
    setErrors({});
    save.mutate({ documentId: review.result.document_id, record: checked.record });
  }

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-7xl flex-col gap-6 px-4 py-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-xl font-semibold">Trích xuất biên bản nghiệm thu</h1>
            <p className="mt-1 text-muted-foreground">
              Tải bản scan biên bản lên để đọc tự động, kiểm tra lại các trường và lưu vào hồ sơ dự án.
            </p>
          </div>
          {review && (
            <Button variant="outline" onClick={reset} disabled={save.isPending}>
              <RotateCcwIcon />
              Trích xuất tệp khác
            </Button>
          )}
        </header>

        {!canExtract ? (
          <p className="rounded-lg border bg-muted/40 p-4 text-muted-foreground">
            Tài khoản của bạn không được giao dự án nào nên không thể trích xuất biên bản nghiệm thu.
          </p>
        ) : !review || !form ? (
          extract.isPending ? (
            <div
              role="status"
              className="flex flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed px-6 py-12 text-center"
            >
              <Loader2Icon className="size-8 animate-spin text-primary" aria-hidden />
              <p className="font-medium">Đang OCR và trích xuất…</p>
              {fileName && <p className="text-xs text-muted-foreground">{fileName}</p>}
            </div>
          ) : (
            <section aria-label="Tải bản scan" className="grid max-w-3xl gap-4">
              <div className="grid max-w-xs gap-1.5">
                <label htmlFor={projectSelectId} className="font-medium">
                  Dự án
                </label>
                <Select
                  items={Object.fromEntries(user.project_codes.map((code) => [code, code]))}
                  value={project}
                  onValueChange={(value) => setProject(value)}
                >
                  <SelectTrigger id={projectSelectId} className="w-full">
                    <SelectValue placeholder="Chọn dự án" />
                  </SelectTrigger>
                  <SelectContent>
                    {user.project_codes.map((code) => (
                      <SelectItem key={code} value={code}>
                        {code}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
              <DropZone
                disabled={!project}
                onFile={(file) => {
                  setFileName(file.name);
                  extract.mutate(file);
                }}
              />
            </section>
          )
        ) : (
          <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,55fr)_minmax(0,45fr)]">
            <DocumentPages documentId={review.result.document_id} fallbackTitle={review.fileName} />
            <section aria-label="Thông tin trích xuất" className="grid min-w-0 gap-4">
              {saved && (
                <p
                  role="status"
                  className="flex items-start gap-2 rounded-lg border border-success/40 bg-success/8 p-3 text-success"
                >
                  <CircleCheckIcon className="mt-0.5 size-4 shrink-0" aria-hidden />
                  <span>
                    Đã lưu biên bản {form.record_no} vào hồ sơ dự án {form.project_code}.
                  </span>
                </p>
              )}
              {!saved && review.result.warnings.length > 0 && (
                <div
                  role="note"
                  className="flex items-start gap-2 rounded-lg border border-primary/50 bg-primary/6 p-3"
                >
                  <TriangleAlertIcon className="mt-0.5 size-4 shrink-0 text-warning" aria-hidden />
                  <div className="grid gap-1">
                    <p className="font-medium">Cần lưu ý khi kiểm tra</p>
                    <ul className="list-disc space-y-0.5 pl-4">
                      {review.result.warnings.map((warning, index) => (
                        <li key={index}>{warning}</li>
                      ))}
                    </ul>
                  </div>
                </div>
              )}
              <form
                noValidate
                onSubmit={(event) => {
                  event.preventDefault();
                  onSave();
                }}
                className="grid gap-6"
              >
                <RecordFormFields
                  form={form}
                  onChange={setForm}
                  confidences={review.result.confidences}
                  errors={errors}
                  projectCodes={user.project_codes}
                  readOnly={saved}
                />
                {!saved && (
                  <div className="flex flex-wrap items-center gap-2 border-t pt-4">
                    <Button type="submit" disabled={save.isPending}>
                      {save.isPending ? <Loader2Icon className="animate-spin" /> : <SaveIcon />}
                      Lưu vào hồ sơ dự án
                    </Button>
                    <Button type="button" variant="ghost" onClick={reset} disabled={save.isPending}>
                      Trích xuất tệp khác
                    </Button>
                  </div>
                )}
              </form>
            </section>
          </div>
        )}
      </div>
    </div>
  );
}

/** Inline page image(s) of the uploaded scan, with page tabs when there are several pages. */
function DocumentPages({ documentId, fallbackTitle }: { documentId: string; fallbackTitle: string }) {
  const [page, setPage] = useState(1);
  const doc = useQuery({ queryKey: ["document", documentId], queryFn: () => getDocument(documentId) });
  const pageCount = doc.data?.page_count ?? 1;
  const title = doc.data?.title ?? fallbackTitle;
  return (
    <section aria-label="Bản scan" className="grid min-w-0 gap-3 lg:sticky lg:top-0">
      {pageCount > 1 && (
        <Tabs value={page} onValueChange={(value) => setPage(Number(value))}>
          <TabsList>
            {Array.from({ length: pageCount }, (_, index) => (
              <TabsTrigger key={index + 1} value={index + 1}>
                Trang {index + 1}
              </TabsTrigger>
            ))}
          </TabsList>
        </Tabs>
      )}
      <PageImage documentId={documentId} page={page} title={title} />
    </section>
  );
}
