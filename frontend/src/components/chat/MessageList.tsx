import { useEffect, useRef } from "react";
import type { MessageOut } from "@/api/types";
import type { LiveTurn } from "@/api/useChatStream";
import { precedingQuestion } from "@/lib/chatMessages";
import { FOCUS_RING } from "@/lib/focus";
import { COLUMN } from "./layout";
import { MessageBubble, UserBubble } from "./MessageBubble";

export function MessageList({
  messages,
  turn,
  busy,
  onRetry,
}: {
  messages: readonly MessageOut[];
  turn: LiveTurn | null;
  busy: boolean;
  onRetry?: (question: string) => void;
}) {
  const sentinel = useRef<HTMLDivElement>(null);
  const nearBottom = useRef(true);
  const hadTurn = useRef(false);

  useEffect(() => {
    const started = turn !== null && !hadTurn.current;
    hadTurn.current = turn !== null;
    if (nearBottom.current || started) {
      sentinel.current?.scrollIntoView?.({ block: "end" });
    }
  }, [messages.length, turn]);

  return (
    <div
      role="log"
      aria-label="Messages"
      aria-live="polite"
      aria-busy={busy ? "true" : undefined}
      tabIndex={0}
      onScroll={(e) => {
        const el = e.currentTarget;
        nearBottom.current =
          el.scrollHeight - el.scrollTop - el.clientHeight <= 80;
      }}
      className={`min-h-0 flex-1 overflow-y-auto ${FOCUS_RING}`}
    >
      <div className={`${COLUMN} space-y-6 py-6`}>
        {messages.map((m, i) => (
          <MessageBubble
            key={m.id}
            message={m}
            retryQuestion={
              m.role === "assistant" && m.status === "error"
                ? precedingQuestion(messages, i)
                : null
            }
            onRetry={onRetry}
            retryDisabled={busy}
          />
        ))}
        {turn !== null && (
          <>
            <UserBubble text={turn.question} />
            {turn.assistant !== null && (
              <MessageBubble live content={turn.assistant.content} />
            )}
          </>
        )}
        <div ref={sentinel} />
      </div>
    </div>
  );
}
