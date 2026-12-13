import { useId, useLayoutEffect, useRef, type RefObject } from "react";
import { ArrowUp, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  canSend,
  COMPOSER_PLACEHOLDER,
  counterLabel,
  isOverLimit,
} from "@/lib/chatMessages";
import { FOCUS_RING } from "@/lib/focus";
import { ICON_PROPS } from "@/lib/icons";

const MAX_HEIGHT = 200;

export function Composer({
  value,
  onChange,
  onSubmit,
  disabled,
  busy = false,
  textareaRef,
  placeholder = COMPOSER_PLACEHOLDER,
}: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  disabled: boolean;
  busy?: boolean;
  textareaRef?: RefObject<HTMLTextAreaElement | null>;
  placeholder?: string;
}) {
  const counterId = useId();
  const fallback = useRef<HTMLTextAreaElement | null>(null);
  const ref = textareaRef ?? fallback;
  const label = counterLabel(value);
  const over = isOverLimit(value);

  useLayoutEffect(() => {
    const el = ref.current;
    if (el === null) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
    el.style.overflowY = el.scrollHeight > MAX_HEIGHT ? "auto" : "hidden";
  }, [value, ref]);

  return (
    <form
      aria-label="Ask a question"
      onSubmit={(e) => {
        e.preventDefault();
        if (!disabled && canSend(value)) onSubmit();
      }}
      className="flex items-end gap-2 rounded-[16px] border border-input-border bg-surface p-3 shadow-(--shadow-composer) has-[textarea:focus-visible]:outline-2 has-[textarea:focus-visible]:outline-offset-2 has-[textarea:focus-visible]:outline-ring"
    >
      <textarea
        ref={ref}
        aria-label="Message"
        rows={1}
        value={value}
        placeholder={placeholder}
        disabled={disabled}
        aria-describedby={label !== null ? counterId : undefined}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Enter" || e.shiftKey) return;
          if (e.nativeEvent.isComposing || e.nativeEvent.keyCode === 229)
            return;
          e.preventDefault();
          if (!disabled && canSend(value)) onSubmit();
        }}
        className="max-h-[200px] min-w-0 flex-1 resize-none bg-transparent px-2 py-1 text-[15px] leading-6 text-fg outline-none placeholder:text-fg-faint disabled:opacity-60"
      />
      {label !== null && (
        <span className="flex h-8 shrink-0 items-center">
          <span
            id={counterId}
            data-over-limit={over ? "" : undefined}
            className={`text-[12.5px] leading-[18px] tabular-nums ${over ? "text-danger" : "text-fg-faint"}`}
          >
            {label}
          </span>
        </span>
      )}
      <Button
        type="submit"
        size="icon"
        aria-label="Send message"
        title="Send message"
        disabled={disabled || !canSend(value)}
        className={`rounded-full bg-primary text-primary-foreground hover:bg-primary-hover focus-visible:border-transparent focus-visible:ring-0 disabled:opacity-40 pointer-coarse:size-11 ${FOCUS_RING}`}
      >
        {busy ? (
          <Loader2
            {...ICON_PROPS}
            className="animate-spin motion-reduce:animate-none"
          />
        ) : (
          <ArrowUp {...ICON_PROPS} />
        )}
      </Button>
    </form>
  );
}
