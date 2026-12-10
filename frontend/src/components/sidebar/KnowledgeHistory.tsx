import { useState } from "react";
import { useMatch, useNavigate } from "react-router";
import { apiClient, type ApiClient } from "@/api/client";
import type { ChatSummary } from "@/api/types";
import {
  useChats,
  useCreateChat,
  useDeleteChat,
  useRenameChat,
} from "@/api/useChats";
import { Button } from "@/components/ui/button";
import {
  chatErrorMessage,
  groupChatsByDate,
  LOADING_CHATS_MESSAGE,
  NO_CHATS_MESSAGE,
  titleToSave,
} from "@/lib/chatHistory";
import { ChatHistoryRow } from "./ChatHistoryRow";
import { DeleteChatDialog } from "./DeleteChatDialog";

const CAPTION = "text-[12.5px] leading-[18px]";

const SKELETON_ROWS = [0, 1, 2, 3, 4];

function ChatListSkeleton() {
  return (
    <>
      <span role="status" className="sr-only">
        {LOADING_CHATS_MESSAGE}
      </span>
      <div aria-hidden="true" className="space-y-1">
        {SKELETON_ROWS.map((i) => (
          <div
            key={i}
            data-skeleton-row=""
            className="h-9 w-full animate-pulse rounded-[10px] bg-subtle motion-reduce:animate-none"
          />
        ))}
      </div>
    </>
  );
}

export function KnowledgeHistory({
  client = apiClient,
}: {
  client?: ApiClient;
}) {
  const chats = useChats("kb", client);
  const [rowMessages, setRowMessages] = useState<Record<string, string>>({});
  const rename = useRenameChat(client, (id, err) =>
    setRowMessages((m) => ({ ...m, [id]: chatErrorMessage(err) })),
  );
  const del = useDeleteChat(client);
  const create = useCreateChat(client);
  const navigate = useNavigate();
  const activeId = useMatch("/knowledge/:chatId")?.params.chatId;

  const [renamingId, setRenamingId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<ChatSummary | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteMessage, setDeleteMessage] = useState<string | null>(null);
  const [listMessage, setListMessage] = useState<string | null>(null);
  const [focusNewChat, setFocusNewChat] = useState(false);

  // Opening any chat (for example a successful New chat) clears a stale
  // list-level error. A failed delete-then-create leaves no open chat, so its
  // message survives until the next action.
  const [seenActiveId, setSeenActiveId] = useState(activeId);
  if (seenActiveId !== activeId) {
    setSeenActiveId(activeId);
    if (activeId !== undefined) setListMessage(null);
  }

  function saveRename(chat: ChatSummary, draft: string) {
    setRenamingId(null);
    const next = titleToSave(draft, chat.title);
    if (next === null) return;
    setRowMessages((m) => {
      const rest = { ...m };
      delete rest[chat.id];
      return rest;
    });
    rename.mutate({ id: chat.id, title: next });
  }

  async function confirmDelete() {
    if (deleting === null) return;
    const chat = deleting;
    setDeleteBusy(true);
    setDeleteMessage(null);
    setListMessage(null);
    try {
      await del.mutateAsync(chat.id);
    } catch (err) {
      setDeleteMessage(chatErrorMessage(err));
      setDeleteBusy(false);
      return;
    }
    setFocusNewChat(true);
    if (chat.id === activeId) {
      try {
        const fresh = await create.mutateAsync();
        navigate(`/knowledge/${fresh.id}`);
      } catch (err) {
        navigate("/knowledge");
        setListMessage(chatErrorMessage(err));
      }
    }
    setDeleteBusy(false);
    setDeleting(null);
  }

  function cancelDelete() {
    if (deleting !== null) {
      const id = deleting.id;
      setFocusNewChat(false);
      setTimeout(() => {
        document
          .querySelector<HTMLElement>(`[data-row-actions="${CSS.escape(id)}"]`)
          ?.focus();
      }, 0);
    }
    setDeleting(null);
    setDeleteMessage(null);
  }

  const pending = chats.isPending;
  let body;
  if (pending) {
    body = <ChatListSkeleton />;
  } else if (chats.isError) {
    body = (
      <div className="px-2 py-2">
        <p role="alert" className={`${CAPTION} text-destructive`}>
          {chatErrorMessage(chats.error)}
        </p>
        <Button
          type="button"
          variant="outline"
          size="lg"
          onClick={() => {
            setListMessage(null);
            void chats.refetch();
          }}
          className="mt-2 rounded-[10px] bg-surface px-3 text-fg hover:bg-subtle"
        >
          Try again
        </Button>
      </div>
    );
  } else if (chats.data.length === 0) {
    body = (
      <ul>
        <li className={`px-2 py-2 ${CAPTION} text-fg-muted`}>
          {NO_CHATS_MESSAGE}
        </li>
      </ul>
    );
  } else {
    body = groupChatsByDate(chats.data, new Date()).map((group, i) => (
      <section
        key={group.label}
        aria-label={group.label}
        className={i === 0 ? "" : "mt-3"}
      >
        <h3 className={`px-2 py-1 ${CAPTION} font-normal text-fg-muted`}>
          {group.label}
        </h3>
        <ul className="space-y-1">
          {group.chats.map((chat) => (
            <ChatHistoryRow
              key={chat.id}
              chat={chat}
              active={chat.id === activeId}
              renaming={renamingId === chat.id}
              busy={rename.isPending && rename.variables?.id === chat.id}
              message={rowMessages[chat.id] ?? null}
              onStartRename={(c) => {
                setRowMessages({});
                setListMessage(null);
                setRenamingId(c.id);
              }}
              onSaveRename={saveRename}
              onCancelRename={() => setRenamingId(null)}
              onDelete={(c) => {
                setRowMessages({});
                setDeleteMessage(null);
                setDeleting(c);
              }}
            />
          ))}
        </ul>
      </section>
    ));
  }

  return (
    <section
      aria-label="Company Knowledge chats"
      aria-busy={pending ? "true" : undefined}
      className="flex-1 overflow-y-auto px-3 pt-1 pb-3"
    >
      {listMessage !== null && (
        <p role="alert" className={`px-2 py-1 ${CAPTION} text-destructive`}>
          {listMessage}
        </p>
      )}
      {body}
      <DeleteChatDialog
        open={deleting !== null}
        busy={deleteBusy}
        message={deleteMessage}
        onConfirm={() => void confirmDelete()}
        onCancel={cancelDelete}
        onCloseAutoFocus={(e) => {
          e.preventDefault();
          if (focusNewChat) {
            setFocusNewChat(false);
            document.querySelector<HTMLElement>("[data-new-chat]")?.focus();
          }
        }}
      />
    </section>
  );
}
