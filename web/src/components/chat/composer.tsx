"use client";

import { Loader2Icon, SendIcon } from "lucide-react";
import { useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";

import { Button } from "@/components/ui/button";

const MAX_LINES = 6;
const MAX_CHARS = 4000;

type Props = {
  disabled: boolean;
  sending: boolean;
  onSend: (text: string) => Promise<boolean>;
};

/** Autosizing textarea (max 6 lines): Enter sends, Shift+Enter inserts a newline. */
export function Composer({ disabled, sending, onSend }: Props) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    const style = getComputedStyle(el);
    const line = parseFloat(style.lineHeight) || 22;
    const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    const max = line * MAX_LINES + padding;
    el.style.height = `${Math.min(el.scrollHeight, max)}px`;
    el.style.overflowY = el.scrollHeight > max ? "auto" : "hidden";
  }, [text]);

  const blocked = disabled || sending;
  const canSend = !blocked && text.trim().length > 0;

  async function submit() {
    if (!canSend) return;
    const value = text.trim();
    if (await onSend(value)) setText("");
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void submit();
    }
  }

  return (
    <form
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        void submit();
      }}
      className="flex items-end gap-2 rounded-lg border bg-background p-2 focus-within:border-primary"
    >
      <label htmlFor="chat-input" className="sr-only">
        Tin nhắn cho trợ lý
      </label>
      <textarea
        id="chat-input"
        ref={ref}
        rows={1}
        value={text}
        maxLength={MAX_CHARS}
        disabled={blocked}
        placeholder={disabled ? "Đang chờ lượt chạy hiện tại kết thúc…" : "Nhập câu hỏi…"}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
        className="min-h-9 flex-1 resize-none bg-transparent px-2 py-1.5 leading-[1.6] outline-none placeholder:text-muted-foreground focus-visible:outline-none disabled:cursor-not-allowed disabled:opacity-60"
      />
      <Button type="submit" size="icon" aria-label="Gửi" disabled={!canSend}>
        {sending ? <Loader2Icon className="animate-spin" /> : <SendIcon />}
      </Button>
    </form>
  );
}
