import { useContext, useState, type ReactNode } from "react";
import { AuthContext } from "@/auth/AuthContext";
import {
  EMPTY_CHAT_HINT,
  EXAMPLE_QUESTIONS,
  EXAMPLES_LABEL,
  greeting,
} from "@/lib/emptyChat";
import { FOCUS_RING } from "@/lib/focus";
import { COLUMN } from "./layout";

export function EmptyChat({
  children,
  onExample,
  disabled,
  now,
}: {
  children: ReactNode;
  onExample: (question: string) => void;
  disabled?: boolean;
  now?: Date;
}) {
  const email = useContext(AuthContext)?.user?.email ?? null;
  const [captured] = useState(() => now ?? new Date());
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div className={`${COLUMN} my-auto py-6 text-center`}>
        <h2 className="font-serif text-[28px] leading-9 font-semibold text-fg">
          {greeting(email, captured)}
        </h2>
        <p className="mt-2 text-[15px] leading-6 text-fg-muted">
          {EMPTY_CHAT_HINT}
        </p>
        <div className="mt-6 text-left">{children}</div>
        <ul
          aria-label={EXAMPLES_LABEL}
          className="mt-4 flex flex-wrap justify-center gap-2"
        >
          {EXAMPLE_QUESTIONS.map((q) => (
            <li key={q}>
              <button
                type="button"
                disabled={disabled}
                onClick={() => onExample(q)}
                className={`rounded-[10px] border border-border bg-surface px-3 py-2 text-left font-sans text-sm leading-5 font-medium text-fg-muted hover:bg-subtle hover:text-fg disabled:opacity-40 pointer-coarse:min-h-11 ${FOCUS_RING}`}
              >
                {q}
              </button>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
