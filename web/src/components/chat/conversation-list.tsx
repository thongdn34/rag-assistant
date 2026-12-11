"use client";

import { useQuery } from "@tanstack/react-query";
import { Loader2Icon, PlusIcon } from "lucide-react";
import Link from "next/link";

import { Button } from "@/components/ui/button";
import { listConversations } from "@/lib/api/endpoints";
import { formatRelative } from "@/lib/format";
import { cn } from "@/lib/utils";

type Props = {
  activeId: string | null;
  onNavigate?: () => void;
};

export function ConversationList({ activeId, onNavigate }: Props) {
  const query = useQuery({ queryKey: ["conversations"], queryFn: listConversations });
  return (
    <nav aria-label="Hội thoại" className="flex h-full min-h-0 flex-col">
      <div className="shrink-0 p-3">
        <Button
          variant="outline"
          className="w-full justify-start"
          nativeButton={false}
          render={<Link href="/chat" onClick={onNavigate} />}
        >
          <PlusIcon />
          Hội thoại mới
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-3">
        {query.isPending ? (
          <Loader2Icon className="mx-auto mt-4 size-4 animate-spin text-muted-foreground" aria-label="Đang tải" />
        ) : query.isError ? (
          <p className="px-2 text-destructive">{query.error.message}</p>
        ) : query.data.length === 0 ? (
          <p className="px-2 text-muted-foreground">Chưa có hội thoại.</p>
        ) : (
          <ul className="flex flex-col gap-0.5">
            {query.data.map((conversation) => {
              const active = conversation.id === activeId;
              return (
                <li key={conversation.id}>
                  <Link
                    href={`/chat/${conversation.id}`}
                    onClick={onNavigate}
                    aria-current={active ? "page" : undefined}
                    className={cn(
                      "flex flex-col gap-0.5 rounded-lg px-2 py-2 transition-colors hover:bg-muted",
                      active && "bg-muted",
                    )}
                  >
                    <span className="truncate">{conversation.title || "Hội thoại"}</span>
                    <span className="text-xs text-muted-foreground">{formatRelative(conversation.updated_at)}</span>
                  </Link>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </nav>
  );
}
