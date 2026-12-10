import { apiClient, type ApiClient } from "./client";
import { parseSse } from "./sse";
import type { ChatDetail, ChatStreamEvent, MessageOut } from "./types";

export function getChat(
  id: string,
  client: ApiClient = apiClient,
  signal?: AbortSignal,
): Promise<ChatDetail> {
  return client.request<ChatDetail>(`/chats/${encodeURIComponent(id)}`, {
    method: "GET",
    signal,
  });
}

/** The stream ended without done/error, or carried data that could not be read. */
export class StreamInterruptedError extends Error {
  constructor(message = "The answer stream was interrupted.") {
    super(message);
    this.name = "StreamInterruptedError";
  }
}

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

function isMessage(v: unknown): v is MessageOut {
  return (
    isRecord(v) &&
    typeof v.id === "string" &&
    typeof v.content === "string" &&
    (v.status === "complete" ||
      v.status === "not_found" ||
      v.status === "error") &&
    Array.isArray(v.citations)
  );
}

/** Returns the typed event, or null for an unknown event name. Throws on a bad shape. */
function toEvent(name: string, raw: string): ChatStreamEvent | null {
  if (
    name !== "meta" &&
    name !== "token" &&
    name !== "done" &&
    name !== "error"
  ) {
    return null;
  }
  let d: unknown;
  try {
    d = JSON.parse(raw);
  } catch {
    throw new StreamInterruptedError();
  }
  if (!isRecord(d)) throw new StreamInterruptedError();
  if (name === "meta" && typeof d.message_id === "string") {
    return {
      type: "meta",
      message_id: d.message_id,
      rewritten_query:
        typeof d.rewritten_query === "string" ? d.rewritten_query : null,
    };
  }
  if (name === "token" && typeof d.text === "string") {
    return { type: "token", text: d.text };
  }
  if (name === "done" && isMessage(d.message)) {
    return { type: "done", message: d.message };
  }
  if (
    name === "error" &&
    typeof d.code === "string" &&
    typeof d.message === "string"
  ) {
    return { type: "error", code: d.code, message: d.message };
  }
  throw new StreamInterruptedError();
}

/**
 * POSTs a question and yields the typed events. A pre-stream failure rejects with
 * the ApiError before any event; a cut stream rejects with StreamInterruptedError.
 */
export async function* streamMessage(
  chatId: string,
  content: string,
  opts: { client?: ApiClient; signal?: AbortSignal } = {},
): AsyncGenerator<ChatStreamEvent, void, void> {
  const client = opts.client ?? apiClient;
  const { signal } = opts;
  const res = await client.stream(
    `/chats/${encodeURIComponent(chatId)}/messages`,
    {
      method: "POST",
      json: { content },
      headers: { Accept: "text/event-stream" },
      signal,
    },
  );
  if (res.body === null) throw new StreamInterruptedError();

  try {
    for await (const frame of parseSse(res.body, signal)) {
      const ev = toEvent(frame.event, frame.data);
      if (ev === null) continue;
      yield ev;
      if (ev.type === "done" || ev.type === "error") return;
    }
  } catch (e) {
    if (signal?.aborted) {
      throw e instanceof DOMException && e.name === "AbortError"
        ? e
        : new DOMException("The request was aborted.", "AbortError");
    }
    if (e instanceof StreamInterruptedError) throw e;
    throw new StreamInterruptedError();
  }
  if (signal?.aborted) {
    throw new DOMException("The request was aborted.", "AbortError");
  }
  throw new StreamInterruptedError();
}
