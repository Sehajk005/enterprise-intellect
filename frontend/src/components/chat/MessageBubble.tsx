import { memo } from "react";
import { Info, RotateCcw } from "lucide-react";
import type { MessageOut } from "@/api/types";
import { AnswerMarkdown } from "./AnswerMarkdown";
import { CitationList } from "./CitationList";
import {
  assistantNotice,
  RETRY_LABEL,
  THINKING_LABEL,
} from "@/lib/chatMessages";
import { FOCUS_RING } from "@/lib/focus";

type Props =
  | {
      message: MessageOut;
      live?: undefined;
      content?: undefined;
      retryQuestion?: string | null;
      onRetry?: (question: string) => void;
      retryDisabled?: boolean;
    }
  | {
      live: true;
      content: string;
      message?: undefined;
      retryQuestion?: undefined;
      onRetry?: undefined;
      retryDisabled?: undefined;
    };

function Notice({ text }: { text: string }) {
  return (
    <span className="mt-2 block font-sans text-[12.5px] leading-[18px] text-danger first:mt-0">
      {text}
    </span>
  );
}

export function UserBubble({ text }: { text: string }) {
  return (
    <div className="ml-auto max-w-[80%] rounded-[16px] bg-subtle px-4 py-3 text-[15px] leading-6 break-words whitespace-pre-wrap text-fg">
      {text}
    </div>
  );
}

export const MessageBubble = memo(function MessageBubble(props: Props) {
  if (props.live) {
    const { content } = props;
    return (
      <div className="font-serif text-[16.5px] leading-[27px] break-words whitespace-pre-wrap text-fg">
        {content === "" ? (
          <span className="flex h-[27px] items-center gap-1">
            <span
              aria-hidden="true"
              className="flex items-center gap-1 motion-reduce:hidden"
            >
              <span className="size-2 animate-pulse rounded-full bg-fg-faint" />
              <span className="size-2 animate-pulse rounded-full bg-fg-faint [animation-delay:150ms]" />
              <span className="size-2 animate-pulse rounded-full bg-fg-faint [animation-delay:300ms]" />
            </span>
            <span className="sr-only font-sans text-[12.5px] leading-[18px] text-fg-faint motion-reduce:not-sr-only">
              {THINKING_LABEL}
            </span>
          </span>
        ) : (
          <>
            {content}
            <span
              data-caret=""
              aria-hidden="true"
              className="inline-block h-[1.1em] w-0.5 bg-fg align-text-bottom"
            />
          </>
        )}
      </div>
    );
  }

  const { message } = props;
  if (message.role === "user") {
    return <UserBubble text={message.content} />;
  }
  if (message.status === "not_found") {
    return (
      <div
        data-state="not-found"
        className="flex items-start gap-2 font-serif text-[16.5px] leading-[27px] break-words text-fg-muted"
      >
        <Info
          size={16}
          strokeWidth={1.75}
          aria-hidden="true"
          className="mt-1 shrink-0"
        />
        <p className="min-w-0">{message.content}</p>
      </div>
    );
  }
  const notice = assistantNotice(message);
  const showSources =
    message.status === "complete" && message.citations.length > 0;
  const { retryQuestion, onRetry, retryDisabled } = props;
  const showRetry =
    message.status === "error" &&
    typeof retryQuestion === "string" &&
    retryQuestion !== "" &&
    onRetry !== undefined;
  return (
    <div
      data-state={message.status === "error" ? "error" : undefined}
      className="font-serif text-[16.5px] leading-[27px] break-words text-fg"
    >
      {message.content !== "" && <AnswerMarkdown content={message.content} />}
      {showSources && <CitationList citations={message.citations} />}
      {notice !== null && <Notice text={notice} />}
      {showRetry && (
        <button
          type="button"
          disabled={retryDisabled}
          onClick={() => onRetry(retryQuestion)}
          className={`mt-2 inline-flex h-8 items-center gap-1 rounded-[10px] border border-border bg-surface px-3 font-sans text-sm leading-5 font-medium text-fg hover:bg-subtle disabled:opacity-40 pointer-coarse:h-11 ${FOCUS_RING}`}
        >
          <RotateCcw size={18} strokeWidth={1.75} aria-hidden="true" />
          {RETRY_LABEL}
        </button>
      )}
    </div>
  );
});
