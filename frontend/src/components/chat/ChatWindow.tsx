import { useCallback, useEffect, useRef, useState } from "react";
import { FileX } from "lucide-react";
import { Link } from "react-router";
import { apiClient, type ApiClient } from "@/api/client";
import { isApiError } from "@/api/errors";
import { useChat } from "@/api/useChat";
import { useChatStream } from "@/api/useChatStream";
import type { ChatMode } from "@/api/types";
import { chatErrorMessage } from "@/lib/chatHistory";
import {
  BACK_TO_CHATS,
  CHAT_NOT_FOUND_MESSAGE,
  DOCUMENT_COMPOSER_PLACEHOLDER,
  LOADING_CHAT_MESSAGE,
} from "@/lib/chatMessages";
import { FOCUS_RING } from "@/lib/focus";
import { ICON_PROPS } from "@/lib/icons";
import { Composer } from "./Composer";
import { EmptyChat } from "./EmptyChat";
import { COLUMN } from "./layout";
import { MessageList } from "./MessageList";

const SECONDARY_BUTTON = `inline-flex h-9 pointer-coarse:h-11 items-center rounded-[10px] border border-border bg-surface px-4 text-sm leading-5 font-medium text-fg hover:bg-subtle ${FOCUS_RING}`;

export function ChatWindow({
  chatId,
  client = apiClient,
  mode = "kb",
  composerLock = null,
  readOnlyNotice = null,
}: {
  chatId: string;
  client?: ApiClient;
  mode?: ChatMode;
  /** Disables the composer and shows this text as its placeholder (spec 4.4.2). */
  composerLock?: string | null;
  /** A visible line above the composer when the chat is read-only (spec 4.4.4). */
  readOnlyNotice?: string | null;
}) {
  const chat = useChat(chatId, client);
  const { turn, busy, sendError, send } = useChatStream(chatId, client);
  const [draft, setDraft] = useState("");
  const textarea = useRef<HTMLTextAreaElement>(null);
  const sentRef = useRef(false);
  const wasBusy = useRef(false);

  useEffect(() => {
    if (wasBusy.current && !busy && sentRef.current) {
      textarea.current?.focus();
    }
    wasBusy.current = busy;
  }, [busy]);

  async function submitQuestion(q: string) {
    setDraft("");
    sentRef.current = true;
    const result = await send(q);
    if (result === "rejected") setDraft(q);
  }

  const retry = useCallback(
    (q: string) => {
      sentRef.current = true;
      void send(q);
    },
    [send],
  );

  // A failed background refetch keeps the loaded conversation on screen.
  if (chat.isError && chat.data === undefined) {
    const err = chat.error;
    if (isApiError(err) && (err.status === 404 || err.status === 422)) {
      return (
        <div className="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
          <p className="text-[15px] leading-6 text-fg-muted">
            {CHAT_NOT_FOUND_MESSAGE}
          </p>
          <Link
            to={mode === "upload" ? "/documents" : "/knowledge"}
            className={SECONDARY_BUTTON}
          >
            {BACK_TO_CHATS}
          </Link>
        </div>
      );
    }
    return (
      <div className="flex h-full flex-col items-center justify-center gap-4 px-6 text-center">
        <p role="alert" className="text-[15px] leading-6 text-danger">
          {chatErrorMessage(err)}
        </p>
        <button
          type="button"
          onClick={() => void chat.refetch()}
          className={SECONDARY_BUTTON}
        >
          Try again
        </button>
      </div>
    );
  }

  const data = chat.data;
  const empty =
    mode === "kb" &&
    data !== undefined &&
    data.messages.length === 0 &&
    turn === null;
  const errorLine =
    sendError !== null ? (
      <p role="alert" className="mb-2 text-[12.5px] leading-[18px] text-danger">
        {sendError}
      </p>
    ) : null;
  const noticeLine =
    readOnlyNotice !== null ? (
      <p
        data-read-only-notice=""
        className="mb-2 flex items-center gap-2 text-[12.5px] leading-[18px] text-fg-muted"
      >
        <FileX
          {...ICON_PROPS}
          className="size-[18px] shrink-0"
          aria-hidden="true"
        />
        {readOnlyNotice}
      </p>
    ) : null;
  const composer = (
    <Composer
      value={draft}
      onChange={setDraft}
      onSubmit={() => void submitQuestion(draft)}
      disabled={!data || busy || composerLock !== null}
      busy={busy}
      textareaRef={textarea}
      placeholder={
        composerLock ??
        (mode === "upload" ? DOCUMENT_COMPOSER_PLACEHOLDER : undefined)
      }
    />
  );
  return (
    <div className="flex h-full min-h-0 flex-col">
      {data ? (
        <header className="flex h-14 shrink-0 items-center justify-between gap-4 px-6">
          <h1
            title={data.title}
            className="min-w-0 truncate text-base leading-6 font-semibold text-fg"
          >
            {data.title}
          </h1>
          <span className="shrink-0 rounded-sm bg-subtle px-2 py-1 text-[12.5px] leading-[18px] text-fg-muted">
            {mode === "upload" ? "My Documents" : "Company Knowledge"}
          </span>
        </header>
      ) : (
        <div className="h-14 shrink-0" />
      )}
      {empty ? (
        <EmptyChat onExample={(q) => void submitQuestion(q)} disabled={busy}>
          {errorLine}
          {composer}
        </EmptyChat>
      ) : data ? (
        <MessageList
          messages={data.messages}
          turn={turn}
          busy={busy}
          onRetry={retry}
        />
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto">
          <div className={`${COLUMN} space-y-6 py-6`}>
            <span role="status" className="sr-only">
              {LOADING_CHAT_MESSAGE}
            </span>
            <div className="ml-auto h-12 w-3/5 animate-pulse rounded-[16px] bg-subtle motion-reduce:animate-none" />
            <div className="h-24 w-full animate-pulse rounded-[16px] bg-subtle motion-reduce:animate-none" />
          </div>
        </div>
      )}
      {!empty && (
        <div className="relative shrink-0">
          <div className="pointer-events-none absolute inset-x-0 -top-6 h-6 bg-linear-to-t from-background to-transparent" />
          <div className={`${COLUMN} pb-4`}>
            {noticeLine}
            {errorLine}
            {composer}
          </div>
        </div>
      )}
    </div>
  );
}
