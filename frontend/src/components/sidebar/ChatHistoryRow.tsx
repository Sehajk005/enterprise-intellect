import { useEffect, useRef } from "react";
import { Loader2, MoreHorizontal } from "lucide-react";
import { Link } from "react-router";
import type { ChatSummary } from "@/api/types";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { CHAT_TITLE_MAX } from "@/lib/chatHistory";
import { FOCUS_RING } from "@/lib/focus";
import { ICON_PROPS } from "@/lib/icons";

export interface ChatHistoryRowProps {
  chat: ChatSummary;
  active: boolean;
  renaming: boolean;
  /** A rename for this row is in flight. */
  busy: boolean;
  /** Rename failure for this row (role="alert"). */
  message: string | null;
  onStartRename(chat: ChatSummary): void;
  onSaveRename(chat: ChatSummary, draft: string): void;
  onCancelRename(): void;
  onDelete(chat: ChatSummary): void;
}

const ITEM =
  "min-h-9 rounded-[10px] px-2 py-2 text-sm leading-5 font-medium text-fg pointer-coarse:min-h-11";
const MENU =
  "min-w-[160px] rounded-[10px] border border-border p-1 shadow-(--shadow-overlay) ring-0 duration-150";

export function ChatHistoryRow({
  chat,
  active,
  renaming,
  busy,
  message,
  onStartRename,
  onSaveRename,
  onCancelRename,
  onDelete,
}: ChatHistoryRowProps) {
  const linkRef = useRef<HTMLAnchorElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const saved = useRef(false);
  const chose = useRef(false);
  const restoreFocus = useRef(false);

  useEffect(() => {
    if (renaming) {
      saved.current = false;
      inputRef.current?.focus();
      inputRef.current?.select();
    } else if (restoreFocus.current) {
      restoreFocus.current = false;
      linkRef.current?.focus();
    }
  }, [renaming]);

  function save(value: string, refocus: boolean) {
    if (saved.current) return;
    saved.current = true;
    restoreFocus.current = refocus;
    onSaveRename(chat, value);
  }

  return (
    <li className="group relative">
      <div
        className={`flex h-9 items-center rounded-[10px] ${
          active ? "bg-subtle" : "hover:bg-subtle"
        }`}
      >
        {active && !renaming && (
          <span
            aria-hidden="true"
            className="absolute top-1/2 left-0 h-4 w-0.5 -translate-y-1/2 rounded-full bg-primary"
          />
        )}
        {renaming ? (
          <input
            ref={inputRef}
            aria-label="Chat title"
            maxLength={CHAT_TITLE_MAX}
            defaultValue={chat.title}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                save(e.currentTarget.value, true);
              } else if (e.key === "Escape") {
                e.preventDefault();
                saved.current = true;
                restoreFocus.current = true;
                onCancelRename();
              }
            }}
            onBlur={(e) => save(e.currentTarget.value, false)}
            className={`h-9 w-full min-w-0 rounded-[10px] border border-input bg-surface px-2 text-sm leading-5 font-medium text-fg ${FOCUS_RING}`}
          />
        ) : (
          <>
            <Link
              ref={linkRef}
              to={`/knowledge/${chat.id}`}
              aria-current={active ? "page" : undefined}
              title={chat.title}
              className={`flex h-9 min-w-0 flex-1 items-center rounded-[10px] px-2 text-sm leading-5 font-medium ${
                active ? "text-fg" : "text-fg-muted"
              } ${FOCUS_RING}`}
            >
              <span className="truncate">{chat.title}</span>
            </Link>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  aria-label={`Actions for ${chat.title}`}
                  title="Chat actions"
                  aria-busy={busy ? "true" : undefined}
                  disabled={busy}
                  data-row-actions={chat.id}
                  className={`mr-1 size-8 shrink-0 rounded-[10px] text-fg-muted opacity-0 group-focus-within:opacity-100 group-hover:opacity-100 hover:bg-surface focus-visible:opacity-100 aria-expanded:bg-surface aria-expanded:opacity-100 disabled:opacity-40 pointer-coarse:size-11 pointer-coarse:opacity-100 ${busy ? "opacity-100" : ""} ${FOCUS_RING}`}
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
                  className={ITEM}
                  onSelect={() => {
                    chose.current = true;
                    onStartRename(chat);
                  }}
                >
                  Rename
                </DropdownMenuItem>
                <DropdownMenuItem
                  variant="destructive"
                  className={ITEM}
                  onSelect={() => {
                    chose.current = true;
                    onDelete(chat);
                  }}
                >
                  Delete
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        )}
      </div>
      {message !== null && (
        <p
          role="alert"
          className="px-2 py-1 text-[12.5px] leading-[18px] text-destructive"
        >
          {message}
        </p>
      )}
    </li>
  );
}
