import { GENERIC_ERROR_MESSAGE, isApiError } from "@/api/errors";
import type { ChatSummary } from "@/api/types";

/** FS-3.1 FR-3.1-03: titles are at most 200 characters. */
export const CHAT_TITLE_MAX = 200;
export const DELETE_CHAT_TITLE = "Delete this chat?";
export const DELETE_CHAT_DESCRIPTION = "This can't be undone.";
export const NO_CHATS_MESSAGE = "No chats yet";
export const LOADING_CHATS_MESSAGE = "Loading chats…";
/** Title the server gives a new chat; mirrors backend repositories/chats.py NEW_CHAT_TITLE. */
export const NEW_CHAT_TITLE = "New chat";

export type ChatGroupLabel =
  "Today" | "Yesterday" | "Previous 7 days" | "Older";

const ORDER: ChatGroupLabel[] = [
  "Today",
  "Yesterday",
  "Previous 7 days",
  "Older",
];

/** Groups by local day boundaries; keeps the server order inside each group. */
export function groupChatsByDate(
  chats: readonly ChatSummary[],
  now: Date,
): { label: ChatGroupLabel; chats: ChatSummary[] }[] {
  const startOfDay = (daysBack: number) =>
    new Date(
      now.getFullYear(),
      now.getMonth(),
      now.getDate() - daysBack,
    ).getTime();
  const today = startOfDay(0);
  const yesterday = startOfDay(1);
  const week = startOfDay(7);
  const buckets: Record<ChatGroupLabel, ChatSummary[]> = {
    Today: [],
    Yesterday: [],
    "Previous 7 days": [],
    Older: [],
  };
  for (const chat of chats) {
    const at = new Date(chat.updated_at).getTime();
    const label: ChatGroupLabel =
      at >= today
        ? "Today"
        : at >= yesterday
          ? "Yesterday"
          : at >= week
            ? "Previous 7 days"
            : "Older";
    buckets[label].push(chat);
  }
  return ORDER.filter((l) => buckets[l].length > 0).map((label) => ({
    label,
    chats: buckets[label],
  }));
}

/** The trimmed title to send, or null when nothing should be sent (empty or unchanged). */
export function titleToSave(draft: string, current: string): string | null {
  const next = draft.trim();
  return next === "" || next === current ? null : next;
}

export function chatErrorMessage(err: unknown): string {
  return isApiError(err) ? err.message : GENERIC_ERROR_MESSAGE;
}
