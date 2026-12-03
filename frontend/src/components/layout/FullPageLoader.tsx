import { Loader2 } from "lucide-react";

export function FullPageLoader() {
  return (
    <div
      role="status"
      className="flex min-h-dvh flex-col items-center justify-center gap-2 bg-background"
    >
      <Loader2
        className="size-8 animate-spin text-fg-muted motion-reduce:animate-none"
        aria-hidden="true"
      />
      <span className="sr-only text-[12.5px] leading-[18px] text-fg-muted motion-reduce:not-sr-only">
        Loading…
      </span>
    </div>
  );
}
