import { CHAT_STATUS_LABELS, type ChatDocumentStatus } from "@/lib/myDocuments";
import { cn } from "@/lib/utils";

const DOT: Record<ChatDocumentStatus, string> = {
  pending: "bg-fg-faint",
  processing: "bg-warning motion-safe:animate-pulse",
  ready: "bg-success",
  failed: "bg-danger",
  deleted: "border border-fg-faint",
};

/** Dot plus the status word for screen readers and the tooltip: colour is never the only signal. */
export function StatusDot({ status }: { status: ChatDocumentStatus }) {
  const label = CHAT_STATUS_LABELS[status];
  return (
    <span data-status={status} title={label} className="inline-flex shrink-0">
      <span
        aria-hidden="true"
        className={cn("size-2 rounded-full", DOT[status])}
      />
      <span className="sr-only">{label}</span>
    </span>
  );
}
