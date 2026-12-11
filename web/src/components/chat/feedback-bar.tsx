"use client";

import { useMutation } from "@tanstack/react-query";
import { CopyIcon, ThumbsDownIcon, ThumbsUpIcon } from "lucide-react";
import { useId, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api/client";
import { sendFeedback } from "@/lib/api/endpoints";
import { cn } from "@/lib/utils";

type Props = {
  runId: string;
  text: string;
  initial: "up" | "down" | null;
};

/** ThumbsUp / ThumbsDown (with comment) / Copy under a completed assistant message. */
export function FeedbackBar({ runId, text, initial }: Props) {
  const commentId = useId();
  const [rating, setRating] = useState<"up" | "down" | null>(initial);
  const [open, setOpen] = useState(false);
  const [comment, setComment] = useState("");
  const mutation = useMutation({
    mutationFn: (input: { rating: "up" | "down"; comment?: string }) =>
      sendFeedback(runId, input.rating, input.comment),
    onSuccess: (result) => {
      setRating(result.rating);
      setOpen(false);
    },
    onError: (error) => toast.error(error instanceof ApiError ? error.message : "Không gửi được phản hồi."),
  });
  const done = rating !== null;

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      toast.success("Đã sao chép");
    } catch {
      toast.error("Không sao chép được.");
    }
  }

  return (
    <div className="flex items-center gap-1 text-muted-foreground">
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label="Câu trả lời hữu ích"
        aria-pressed={rating === "up"}
        disabled={done || mutation.isPending}
        className={cn(rating === "up" && "text-primary disabled:opacity-100")}
        onClick={() => mutation.mutate({ rating: "up" })}
      >
        <ThumbsUpIcon />
      </Button>
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          render={
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label="Câu trả lời chưa đúng"
              aria-pressed={rating === "down"}
              disabled={done || mutation.isPending}
              className={cn(rating === "down" && "text-primary disabled:opacity-100")}
            />
          }
        >
          <ThumbsDownIcon />
        </PopoverTrigger>
        <PopoverContent align="start" className="w-80">
          <form
            className="grid gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              mutation.mutate({ rating: "down", comment: comment.trim() || undefined });
            }}
          >
            <label htmlFor={commentId} className="font-medium">
              Điều gì chưa đúng?
            </label>
            <Textarea
              id={commentId}
              value={comment}
              maxLength={2000}
              rows={3}
              onChange={(event) => setComment(event.target.value)}
            />
            <div className="flex justify-end">
              <Button type="submit" size="sm" disabled={mutation.isPending}>
                Gửi
              </Button>
            </div>
          </form>
        </PopoverContent>
      </Popover>
      <Button variant="ghost" size="icon-sm" aria-label="Sao chép câu trả lời" onClick={copy}>
        <CopyIcon />
      </Button>
      {done && <span className="ml-1 text-xs">Cảm ơn phản hồi</span>}
    </div>
  );
}
