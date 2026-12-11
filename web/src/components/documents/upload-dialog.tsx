"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2Icon, UploadIcon } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { ApiError } from "@/lib/api/client";
import { uploadDocument } from "@/lib/api/endpoints";
import { useSession } from "@/lib/auth/session";
import { aclGroupLabel, DOC_TYPE_LABELS, readableAclGroups } from "@/lib/labels";

const MAX_BYTES = 25 * 1024 * 1024;
const ACCEPT = ".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg";
const ALLOWED_TYPES = new Set(["application/pdf", "image/png", "image/jpeg"]);
const NO_PROJECT = "none";

/** Client-side check mirroring the backend (PDF/PNG/JPEG ≤ 25 MB); null when valid. */
export function validateUploadFile(file: File): string | null {
  const byExtension = /\.(pdf|png|jpe?g)$/i.test(file.name);
  if (!ALLOWED_TYPES.has(file.type) && !byExtension) return "Chỉ hỗ trợ tệp PDF, PNG hoặc JPG.";
  if (file.size > MAX_BYTES) return "Tệp vượt quá dung lượng cho phép (25 MB).";
  if (file.size === 0) return "Tệp rỗng.";
  return null;
}

export function UploadDialog() {
  const { user } = useSession();
  const queryClient = useQueryClient();
  const ids = { file: useId(), title: useId(), project: useId(), type: useId(), acl: useId() };
  const [open, setOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [project, setProject] = useState<string>(NO_PROJECT);
  const [docType, setDocType] = useState<string | null>(null);
  const [aclGroup, setAclGroup] = useState<string | null>(null);

  const projectItems: Record<string, string> = {
    [NO_PROJECT]: "Không thuộc dự án",
    ...Object.fromEntries(user.project_codes.map((code) => [code, code])),
  };
  const aclItems = Object.fromEntries(
    readableAclGroups(user.role, user.acl_groups).map((group) => [group, aclGroupLabel(group)]),
  );

  function reset() {
    setFile(null);
    setFileError(null);
    setTitle("");
    setProject(NO_PROJECT);
    setDocType(null);
    setAclGroup(null);
  }

  const upload = useMutation({
    mutationFn: uploadDocument,
    onSuccess: (doc) => {
      toast.success(
        doc.status === "processing" || doc.status === "pending"
          ? `Đã tải lên “${doc.title}”, đang xử lý.`
          : `Tài liệu “${doc.title}” đã có trong hệ thống.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      setOpen(false);
      reset();
    },
    onError: (error) => toast.error(error instanceof ApiError ? error.message : "Tải lên thất bại."),
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!file || !docType || !aclGroup || fileError) return;
    upload.mutate({
      file,
      title: title.trim() || file.name.replace(/\.[^.]+$/, ""),
      projectCode: project === NO_PROJECT ? undefined : project,
      docType,
      aclGroup,
    });
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next && !upload.isPending) reset();
      }}
    >
      <DialogTrigger render={<Button />}>
        <UploadIcon />
        Tải tài liệu lên
      </DialogTrigger>
      <DialogContent className="sm:max-w-md">
        <form onSubmit={onSubmit} className="grid gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>Tải tài liệu lên</DialogTitle>
            <DialogDescription>PDF, PNG hoặc JPG, tối đa 25 MB.</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            <Label htmlFor={ids.file}>Tệp</Label>
            <Input
              id={ids.file}
              type="file"
              accept={ACCEPT}
              required
              aria-invalid={fileError ? true : undefined}
              aria-describedby={fileError ? `${ids.file}-error` : undefined}
              onChange={(event) => {
                const picked = event.target.files?.[0] ?? null;
                setFile(picked);
                setFileError(picked ? validateUploadFile(picked) : null);
              }}
            />
            {fileError && (
              <p id={`${ids.file}-error`} className="text-destructive" role="alert">
                {fileError}
              </p>
            )}
          </div>
          <div className="grid gap-2">
            <Label htmlFor={ids.title}>Tiêu đề</Label>
            <Input
              id={ids.title}
              value={title}
              maxLength={300}
              placeholder={file ? file.name.replace(/\.[^.]+$/, "") : "Mặc định: tên tệp"}
              onChange={(event) => setTitle(event.target.value)}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor={ids.project}>Dự án</Label>
            <Select items={projectItems} value={project} onValueChange={(value) => setProject(value ?? NO_PROJECT)}>
              <SelectTrigger id={ids.project} className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {Object.entries(projectItems).map(([value, label]) => (
                  <SelectItem key={value} value={value}>
                    {label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid gap-2">
            <Label htmlFor={ids.type}>Loại tài liệu</Label>
            <Select items={DOC_TYPE_LABELS} value={docType} onValueChange={(value) => setDocType(value)}>
              <SelectTrigger id={ids.type} className="w-full">
                <SelectValue placeholder="Chọn loại tài liệu" />
              </SelectTrigger>
              <SelectContent>
                {Object.entries(DOC_TYPE_LABELS).map(([value, label]) => (
                  <SelectItem key={value} value={value}>
                    {label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid gap-2">
            <Label htmlFor={ids.acl}>Quyền truy cập</Label>
            <Select items={aclItems} value={aclGroup} onValueChange={(value) => setAclGroup(value)}>
              <SelectTrigger id={ids.acl} className="w-full">
                <SelectValue placeholder="Chọn nhóm được xem" />
              </SelectTrigger>
              <SelectContent>
                {Object.entries(aclItems).map(([value, label]) => (
                  <SelectItem key={value} value={value}>
                    {label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <DialogFooter>
            <Button type="submit" disabled={!file || !!fileError || !docType || !aclGroup || upload.isPending}>
              {upload.isPending && <Loader2Icon className="animate-spin" />}
              Tải lên
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
