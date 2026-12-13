"use client";

import { useQuery } from "@tanstack/react-query";
import { Loader2Icon } from "lucide-react";
import { useState } from "react";

import { getMeeting, listMeetings } from "@/lib/api/endpoints";
import type { Meeting } from "@/lib/api/types";
import { useSession } from "@/lib/auth/session";
import { formatDay } from "@/lib/meetings/format";
import { cn } from "@/lib/utils";

import { MeetingMinutes } from "./meeting-detail";
import { UploadMeetingDialog } from "./upload-meeting-dialog";

const POLL_MS = 3000;

/** Meeting recordings → minutes with decisions and action items (SPEC §9.5). */
export function MeetingsPage() {
  const { user } = useSession();
  const [picked, setPicked] = useState<string | null>(null);
  const allowed = user.role !== "hr";
  const list = useQuery({
    queryKey: ["meetings"],
    queryFn: listMeetings,
    enabled: allowed,
    refetchInterval: (q) => (q.state.data?.some((m) => m.status === "processing") ? POLL_MS : false),
  });
  const selected = list.data?.find((m) => m.id === picked) ?? list.data?.[0];
  const detail = useQuery({
    // The status is part of the key, so the minutes load as soon as processing ends.
    queryKey: ["meeting", selected?.id, selected?.status],
    queryFn: () => getMeeting(selected!.id),
    enabled: !!selected && selected.status !== "processing",
  });

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-7xl flex-col gap-6 px-4 py-6">
        <header className="flex flex-wrap items-end justify-between gap-4">
          <div>
            <h1 className="text-xl font-semibold">Biên bản họp</h1>
            <p className="mt-1 text-muted-foreground">
              Tải bản ghi âm cuộc họp lên để có quyết định và việc cần làm, gắn với nhân viên và RFI của dự án.
            </p>
          </div>
          {allowed && <UploadMeetingDialog onUploaded={setPicked} />}
        </header>

        {!allowed ? (
          <p className="rounded-lg border bg-muted/40 p-4 text-muted-foreground">
            Tài khoản của bạn không được xem biên bản họp dự án.
          </p>
        ) : list.isPending ? (
          <Loading text="Đang tải danh sách biên bản…" />
        ) : list.isError ? (
          <p className="text-destructive">{list.error.message}</p>
        ) : !selected ? (
          <p className="text-muted-foreground">Chưa có biên bản họp nào.</p>
        ) : (
          <div className="grid items-start gap-6 lg:grid-cols-[18rem_minmax(0,1fr)]">
            <ul aria-label="Danh sách biên bản" className="grid gap-2">
              {list.data.map((meeting) => (
                <li key={meeting.id}>
                  <button
                    type="button"
                    aria-current={meeting.id === selected.id ? "true" : undefined}
                    onClick={() => setPicked(meeting.id)}
                    className={cn(
                      "w-full rounded-lg border p-3 text-left transition-colors hover:border-primary",
                      meeting.id === selected.id && "border-primary bg-primary/6",
                    )}
                  >
                    <p className="font-medium">{meeting.title}</p>
                    <p className="text-xs text-muted-foreground">
                      {meeting.project_code} · {formatDay(meeting.meeting_date)}
                    </p>
                    <MeetingStatus meeting={meeting} />
                  </button>
                </li>
              ))}
            </ul>
            {selected.status === "processing" ? (
              <Loading text="Đang chép lời và lập biên bản…" />
            ) : detail.isPending ? (
              <Loading text="Đang tải biên bản…" />
            ) : detail.isError ? (
              <p className="text-destructive">{detail.error.message}</p>
            ) : (
              <MeetingMinutes meeting={detail.data} />
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function Loading({ text }: { text: string }) {
  return (
    <div role="status" className="flex items-center gap-2 text-muted-foreground">
      <Loader2Icon className="size-4 animate-spin" aria-hidden /> {text}
    </div>
  );
}

function MeetingStatus({ meeting }: { meeting: Meeting }) {
  if (meeting.status === "processing") return <p className="text-xs text-muted-foreground">Đang xử lý…</p>;
  if (meeting.status === "failed") return <p className="text-xs text-destructive">Lỗi xử lý</p>;
  return (
    <p className="text-xs text-muted-foreground">
      {meeting.decision_count} quyết định · {meeting.action_count} việc cần làm
    </p>
  );
}
