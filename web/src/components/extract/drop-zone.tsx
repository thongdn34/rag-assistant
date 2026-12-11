"use client";

import { FileUpIcon } from "lucide-react";
import { useId, useRef, useState, type DragEvent } from "react";

import { validateUploadFile } from "@/components/documents/upload-dialog";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const ACCEPT = ".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg";

type Props = {
  disabled?: boolean;
  onFile: (file: File) => void;
};

/** Dashed drop target with a keyboard-operable "Chọn tệp" button; validates PDF/PNG/JPEG ≤ 25 MB. */
export function DropZone({ disabled = false, onFile }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const hintId = useId();
  const [dragging, setDragging] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function pick(file: File | undefined) {
    if (!file) return;
    const problem = validateUploadFile(file);
    setError(problem);
    if (!problem) onFile(file);
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    if (!disabled) pick(event.dataTransfer.files[0]);
  }

  return (
    <div className="grid gap-2">
      <div
        onDragOver={(event) => {
          event.preventDefault();
          if (!disabled) setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        className={cn(
          "flex flex-col items-center justify-center gap-3 rounded-lg border-2 border-dashed px-6 py-12 text-center transition-colors",
          dragging ? "border-primary bg-primary/6" : "border-border bg-muted/40",
          disabled && "opacity-60",
        )}
      >
        <FileUpIcon className="size-8 text-muted-foreground" aria-hidden />
        <p className="max-w-md font-medium">Kéo thả bản scan biên bản (PDF/ảnh) vào đây hoặc chọn tệp</p>
        <p id={hintId} className="text-xs text-muted-foreground">
          PDF, PNG hoặc JPG, tối đa 25 MB.
        </p>
        <Button
          type="button"
          variant="outline"
          disabled={disabled}
          aria-describedby={hintId}
          onClick={() => inputRef.current?.click()}
        >
          Chọn tệp
        </Button>
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPT}
          className="sr-only"
          tabIndex={-1}
          aria-hidden
          onChange={(event) => {
            pick(event.target.files?.[0]);
            event.target.value = "";
          }}
        />
      </div>
      {error && (
        <p className="text-destructive" role="alert">
          {error}
        </p>
      )}
    </div>
  );
}
