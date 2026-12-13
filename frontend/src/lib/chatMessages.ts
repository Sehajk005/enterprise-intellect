import type { MessageOut } from "@/api/types";

export const MESSAGE_MAX_CHARS = 2000;
export const COUNTER_THRESHOLD = 1800;
export const COMPOSER_PLACEHOLDER = "Ask about company policies…";
export const CHAT_NOT_FOUND_MESSAGE =
  "This chat doesn't exist or you don't have access.";
export const BACK_TO_CHATS = "Back to chats";
export const ASSISTANT_UNAVAILABLE_MESSAGE =
  "The assistant is temporarily unavailable, please try again.";
export const ANSWER_INTERRUPTED_LABEL = "Answer interrupted";
export const THINKING_LABEL = "Thinking…";
export const LOADING_CHAT_MESSAGE = "Loading chat…";
export const RETRY_LABEL = "Retry";

/** Content of the nearest user message before `index`, or null if none. */
export function precedingQuestion(
  messages: readonly Pick<MessageOut, "role" | "content">[],
  index: number,
): string | null {
  for (let i = index - 1; i >= 0; i--) {
    if (messages[i].role === "user") return messages[i].content;
  }
  return null;
}

/** Code points, like the server's Pydantic length check. */
export function countChars(text: string): number {
  return Array.from(text).length;
}

export function isOverLimit(text: string): boolean {
  return countChars(text) > MESSAGE_MAX_CHARS;
}

export function canSend(text: string): boolean {
  return text.trim() !== "" && !isOverLimit(text);
}

export function counterLabel(text: string): string | null {
  const n = countChars(text);
  if (n <= COUNTER_THRESHOLD) return null;
  return `${n.toLocaleString("en-US")} / ${MESSAGE_MAX_CHARS.toLocaleString("en-US")}`;
}

export function assistantNotice(
  m: Pick<MessageOut, "status" | "content">,
): string | null {
  if (m.status !== "error") return null;
  return m.content.trim() === ""
    ? ASSISTANT_UNAVAILABLE_MESSAGE
    : ANSWER_INTERRUPTED_LABEL;
}
export const DOCUMENT_COMPOSER_PLACEHOLDER = "Ask about this document…";
