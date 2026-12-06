import { Loader2, MoreHorizontal } from "lucide-react";
import { ICON_PROPS } from "@/lib/icons";
import type { DocumentOut } from "@/api/types";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";

export interface AdminDocumentRowActionsProps {
  doc: DocumentOut;
  /** A Retry for this row is in flight. */
  busy?: boolean;
  onReplace(doc: DocumentOut): void;
  onRetry(doc: DocumentOut): void;
  onDelete(doc: DocumentOut): void;
}

const ITEM =
  "min-h-9 rounded-[10px] px-2 py-2 text-sm leading-5 font-medium text-fg pointer-coarse:min-h-11";
const MENU =
  "min-w-[160px] rounded-[10px] border border-border p-1 shadow-(--shadow-overlay) ring-0 duration-150";

/** The per-row ⋯ menu. Pending and processing rows offer no actions. */
export function AdminDocumentRowActions({
  doc,
  busy = false,
  onReplace,
  onRetry,
  onDelete,
}: AdminDocumentRowActionsProps) {
  if (doc.status !== "ready" && doc.status !== "failed") return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          aria-label={`Actions for ${doc.filename}`}
          aria-busy={busy ? "true" : undefined}
          disabled={busy}
          data-row-actions={doc.id}
          className="size-8 rounded-[10px] text-fg-muted hover:bg-surface aria-expanded:bg-surface disabled:opacity-40 pointer-coarse:size-11"
        >
          {busy ? (
            <Loader2
              strokeWidth={1.75}
              aria-hidden="true"
              className="size-[18px] animate-spin motion-reduce:animate-none"
            />
          ) : (
            <MoreHorizontal {...ICON_PROPS} className="size-[18px]" />
          )}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" sideOffset={4} className={MENU}>
        {doc.status === "ready" ? (
          <DropdownMenuItem className={ITEM} onSelect={() => onReplace(doc)}>
            Replace
          </DropdownMenuItem>
        ) : (
          <DropdownMenuItem className={ITEM} onSelect={() => onRetry(doc)}>
            Retry
          </DropdownMenuItem>
        )}
        <DropdownMenuItem
          variant="destructive"
          className={ITEM}
          onSelect={() => onDelete(doc)}
        >
          Delete
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
