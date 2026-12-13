import { Link } from "react-router";
import type { ChatSummary } from "@/api/types";
import { StatusDot } from "@/components/documents/StatusDot";
import { FOCUS_RING } from "@/lib/focus";
import { chatDocumentStatus } from "@/lib/myDocuments";

export function DocumentHistoryRow({
  chat,
  active,
}: {
  chat: ChatSummary;
  active: boolean;
}) {
  return (
    <li className="relative">
      {active && (
        <span
          aria-hidden="true"
          className="absolute top-1/2 left-0 h-4 w-0.5 -translate-y-1/2 rounded-full bg-primary"
        />
      )}
      <Link
        to={`/documents/${chat.id}`}
        aria-current={active ? "page" : undefined}
        title={chat.title}
        className={`flex h-9 min-w-0 items-center gap-2 rounded-[10px] px-2 text-sm leading-5 font-medium ${
          active ? "bg-subtle text-fg" : "text-fg-muted hover:bg-subtle"
        } ${FOCUS_RING}`}
      >
        <StatusDot status={chatDocumentStatus(chat.document_status)} />
        <span className="min-w-0 truncate">{chat.title}</span>
      </Link>
    </li>
  );
}
