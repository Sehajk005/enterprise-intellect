import { Button } from "@/components/ui/button";
import { countdownLabel } from "@/auth/passkey";
import { useAdminMode } from "@/auth/useAdminMode";

export function AdminSessionBanner() {
  const { minutesLeft, exitAdminMode } = useAdminMode();
  if (minutesLeft === null) return null;
  return (
    <section
      aria-label="Admin session"
      className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-3 border-b border-border bg-[color-mix(in_oklab,var(--color-warning)_10%,var(--color-surface))] px-6 pt-2 pb-[7px] text-sm leading-5 font-medium text-warning"
    >
      <span>{countdownLabel(minutesLeft)}</span>
      <Button
        type="button"
        variant="outline"
        aria-label="Exit Admin Mode"
        onClick={exitAdminMode}
        className="bg-surface px-3 text-fg hover:bg-subtle"
      >
        Exit
      </Button>
    </section>
  );
}
