/** Display helpers for meeting minutes (SPEC §9.5). */

const MAX_BYTES = 25 * 1024 * 1024;
export const AUDIO_ACCEPT = ".wav,.mp3,.m4a,.mp4,.ogg,.webm,audio/*";

/** Client-side check mirroring the backend (WAV/MP3/M4A/OGG/WebM ≤ 25 MB); null when valid. */
export function validateAudioFile(file: File): string | null {
  if (!/\.(wav|mp3|m4a|mp4|ogg|webm)$/i.test(file.name)) return "Chỉ hỗ trợ tệp WAV, MP3, M4A, OGG hoặc WebM.";
  if (file.size > MAX_BYTES) return "Tệp vượt quá dung lượng cho phép (25 MB).";
  if (file.size === 0) return "Tệp rỗng.";
  return null;
}

/** Seconds into a recording as `mm:ss`. */
export function formatClock(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  return `${String(Math.floor(whole / 60)).padStart(2, "0")}:${String(whole % 60).padStart(2, "0")}`;
}

/** A calendar date `YYYY-MM-DD` as `dd/mm/yyyy`, without time-zone shifts. */
export function formatDay(iso: string): string {
  const [year, month, day] = iso.split("-");
  return day && month && year ? `${day}/${month}/${year}` : iso;
}

export const RFI_STATUS_LABELS: Record<string, string> = {
  open: "Đang mở",
  answered: "Đã trả lời",
  closed: "Đã đóng",
};
