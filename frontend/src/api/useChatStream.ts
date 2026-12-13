import { useCallback, useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { chatErrorMessage, NEW_CHAT_TITLE } from "@/lib/chatHistory";
import { apiClient, type ApiClient } from "./client";
import { isApiError } from "./errors";
import { streamMessage } from "./messages";
import type { ChatDetail, MessageOut } from "./types";
import { chatKey } from "./useChat";
import { chatsKey } from "./useChats";

export interface LiveTurn {
  question: string;
  assistant: { content: string } | null;
}
export type SendResult = "streamed" | "rejected" | "ignored" | "aborted";

let localCounter = 0;
const localId = (prefix: string) => `${prefix}-${++localCounter}`;

export function useChatStream(
  chatId: string,
  client: ApiClient = apiClient,
): {
  turn: LiveTurn | null;
  busy: boolean;
  sendError: string | null;
  send(question: string): Promise<SendResult>;
} {
  const queryClient = useQueryClient();
  const [turn, setTurn] = useState<LiveTurn | null>(null);
  const [busy, setBusy] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const controllerRef = useRef<AbortController | null>(null);

  const markStale = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: chatKey(chatId) });
  }, [queryClient, chatId]);

  useEffect(
    () => () => {
      const controller = controllerRef.current;
      if (controller !== null && inFlight.current) {
        controller.abort();
        // The server stores the partial on disconnect: mark the chat stale.
        markStale();
      }
    },
    [markStale],
  );

  const send = useCallback(
    async (question: string): Promise<SendResult> => {
      if (inFlight.current) return "ignored";
      inFlight.current = true;
      // The server titles the chat only when it starts the turn as "New chat".
      const cached = queryClient.getQueryData<ChatDetail>(chatKey(chatId));
      const untitled = cached?.title === NEW_CHAT_TITLE;
      const listMode = cached?.mode ?? "kb";
      const controller = new AbortController();
      controllerRef.current = controller;
      const { signal } = controller;

      setSendError(null);
      setTurn({ question, assistant: null });
      setBusy(true);

      let partial = "";
      let metaId: string | null = null;

      const commit = (assistant: MessageOut) => {
        const userMsg: MessageOut = {
          id: localId("local-user"),
          role: "user",
          content: question,
          status: "complete",
          citations: [],
          created_at: new Date().toISOString(),
        };
        queryClient.setQueryData<ChatDetail>(
          chatKey(chatId),
          (old) =>
            old && { ...old, messages: [...old.messages, userMsg, assistant] },
        );
        setTurn(null);
      };
      const failed = (): MessageOut => ({
        id: metaId ?? localId("local-assistant"),
        role: "assistant",
        content: partial,
        status: "error",
        citations: [],
        created_at: new Date().toISOString(),
      });

      try {
        await queryClient.cancelQueries({ queryKey: chatKey(chatId) });
        for await (const ev of streamMessage(chatId, question, {
          client,
          signal,
        })) {
          if (ev.type === "meta") {
            metaId = ev.message_id;
            setTurn((t) => t && { ...t, assistant: { content: "" } });
          } else if (ev.type === "token") {
            partial += ev.text;
            setTurn(
              (t) =>
                t && {
                  ...t,
                  assistant: {
                    content: (t.assistant?.content ?? "") + ev.text,
                  },
                },
            );
          } else if (ev.type === "done") {
            commit(ev.message);
            markStale();
            if (untitled) {
              void queryClient.invalidateQueries({
                queryKey: chatsKey(listMode),
              });
            }
          } else {
            commit(failed());
            markStale();
          }
        }
        return "streamed";
      } catch (err) {
        if (signal.aborted) return "aborted";
        if (isApiError(err)) {
          setTurn(null);
          setSendError(chatErrorMessage(err));
          if (err.code === "document_deleted") {
            markStale();
            void queryClient.invalidateQueries({
              queryKey: chatsKey(listMode),
            });
          }
          return "rejected";
        }
        // StreamInterruptedError or any other mid-stream failure: treated as a cut.
        commit(failed());
        return "streamed";
      } finally {
        if (!signal.aborted) {
          setBusy(false);
          inFlight.current = false;
        }
      }
    },
    [chatId, client, queryClient, markStale],
  );

  return { turn, busy, sendError, send };
}
