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
import { uploadMeeting } from "@/lib/api/endpoints";
import { useSession } from "@/lib/auth/session";
import { AUDIO_ACCEPT, validateAudioFile } from "@/lib/meetings/format";

export function UploadMeetingDialog({ onUploaded }: { onUploaded: (meetingId: string) => void }) {
  const { user } = useSession();
  const queryClient = useQueryClient();
  const ids = { file: useId(), title: useId(), project: useId(), date: useId() };
  const [open, setOpen] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [project, setProject] = useState<string | null>(user.project_codes[0] ?? null);
  const [date, setDate] = useState("");

  function reset() {
    setFile(null);
    setFileError(null);
    setTitle("");
    setDate("");
  }

  const upload = useMutation({
    mutationFn: uploadMeeting,
    onSuccess: (meeting) => {
      toast.success(
        meeting.status === "processing"
          ? `Đã tải lên “${meeting.title}”, đang chép lời.`
          : `Bản ghi này đã có: “${meeting.title}”.`,
      );
      void queryClient.invalidateQueries({ queryKey: ["meetings"] });
      void queryClient.invalidateQueries({ queryKey: ["meeting", meeting.id] });
      onUploaded(meeting.id);
      setOpen(false);
      reset();
    },
    onError: (error) => toast.error(error instanceof ApiError ? error.message : "Tải lên thất bại."),
  });

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (!file || !project || fileError) return;
    upload.mutate({
      file,
      projectCode: project,
      title: title.trim() || file.name.replace(/\.[^.]+$/, ""),
      meetingDate: date || undefined,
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
        Tải bản ghi âm
      </DialogTrigger>
      <DialogContent className="sm:max-w-md">
        <form onSubmit={onSubmit} className="grid gap-4" noValidate>
          <DialogHeader>
            <DialogTitle>Tải bản ghi âm cuộc họp</DialogTitle>
            <DialogDescription>
              WAV, MP3, M4A, OGG hoặc WebM, tối đa 25 MB. Tệp ghi âm không được lưu lại sau khi chép lời.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            <Label htmlFor={ids.file}>Tệp ghi âm</Label>
            <Input
              id={ids.file}
              type="file"
              accept={AUDIO_ACCEPT}
              required
              aria-invalid={fileError ? true : undefined}
              aria-describedby={fileError ? `${ids.file}-error` : undefined}
              onChange={(event) => {
                const picked = event.target.files?.[0] ?? null;
                setFile(picked);
                setFileError(picked ? validateAudioFile(picked) : null);
              }}
            />
            {fileError && (
              <p id={`${ids.file}-error`} className="text-destructive" role="alert">
                {fileError}
              </p>
            )}
          </div>
          <div className="grid gap-2">
            <Label htmlFor={ids.project}>Dự án</Label>
            <Select
              items={Object.fromEntries(user.project_codes.map((code) => [code, code]))}
              value={project}
              onValueChange={(value) => setProject(value)}
            >
              <SelectTrigger id={ids.project} className="w-full">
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
          <div className="grid gap-2">
            <Label htmlFor={ids.title}>Tiêu đề</Label>
            <Input
              id={ids.title}
              value={title}
              maxLength={200}
              placeholder={file ? file.name.replace(/\.[^.]+$/, "") : "Mặc định: tên tệp"}
              onChange={(event) => setTitle(event.target.value)}
            />
          </div>
          <div className="grid gap-2">
            <Label htmlFor={ids.date}>Ngày họp</Label>
            <Input id={ids.date} type="date" value={date} onChange={(event) => setDate(event.target.value)} />
          </div>
          <DialogFooter>
            <Button type="submit" disabled={!file || !!fileError || !project || upload.isPending}>
              {upload.isPending && <Loader2Icon className="animate-spin" />}
              Tải lên
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
