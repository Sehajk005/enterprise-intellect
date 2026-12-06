import type { DocumentStatus } from "@/api/types";
import { STATUS_LABELS } from "@/lib/adminDocuments";
import { cn } from "@/lib/utils";

const TONE: Record<DocumentStatus, { text: string; dot: string; bg: string }> =
  {
    pending: {
      text: "text-fg-faint",
      dot: "bg-fg-faint",
      bg: "bg-fg-faint/10",
    },
    processing: {
      text: "text-warning",
      dot: "bg-warning motion-safe:animate-pulse",
      bg: "bg-warning/10",
    },
    ready: { text: "text-success", dot: "bg-success", bg: "bg-success/10" },
    failed: { text: "text-danger", dot: "bg-danger", bg: "bg-danger/10" },
  };

/** Dot plus the status word: colour is never the only signal. */
export function StatusBadge({ status }: { status: DocumentStatus }) {
  const tone = TONE[status];
  return (
    <span
      data-status={status}
      className={cn(
        "inline-flex items-center gap-1 rounded-[6px] px-2 py-1 text-[12.5px] leading-[18px]",
        tone.text,
        tone.bg,
      )}
    >
      <span
        aria-hidden="true"
        className={cn("size-2 rounded-full", tone.dot)}
      />
      {STATUS_LABELS[status]}
    </span>
  );
}
