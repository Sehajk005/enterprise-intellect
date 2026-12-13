import { useRef, type RefObject } from "react";
import { MoreHorizontal } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { FOCUS_RING } from "@/lib/focus";
import { ICON_PROPS } from "@/lib/icons";
import {
  DELETE_DOCUMENT_MENU_LABEL,
  DOCUMENT_ACTIONS_LABEL,
} from "@/lib/myDocuments";

const ITEM =
  "min-h-9 rounded-[10px] px-2 py-2 text-sm leading-5 font-medium text-fg pointer-coarse:min-h-11";
const MENU =
  "min-w-[160px] rounded-[10px] border border-border p-1 shadow-(--shadow-overlay) ring-0 duration-150";

/** The document panel's ⋯ menu; its one item opens the delete confirmation. */
export function DocumentPanelMenu({
  triggerRef,
  disabled = false,
  onDelete,
}: {
  triggerRef: RefObject<HTMLButtonElement | null>;
  /** True while a delete is in flight. */
  disabled?: boolean;
  onDelete: () => void;
}) {
  const chose = useRef(false);
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          ref={triggerRef}
          aria-label={DOCUMENT_ACTIONS_LABEL}
          title={DOCUMENT_ACTIONS_LABEL}
          disabled={disabled}
          className={`size-8 shrink-0 rounded-[10px] text-fg-muted hover:bg-subtle aria-expanded:bg-subtle disabled:opacity-40 pointer-coarse:size-11 ${FOCUS_RING}`}
        >
          <MoreHorizontal {...ICON_PROPS} className="size-[18px]" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        sideOffset={4}
        className={MENU}
        onCloseAutoFocus={(e) => {
          if (chose.current) {
            chose.current = false;
            e.preventDefault();
          }
        }}
      >
        <DropdownMenuItem
          variant="destructive"
          className={ITEM}
          onSelect={() => {
            chose.current = true;
            onDelete();
          }}
        >
          {DELETE_DOCUMENT_MENU_LABEL}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
