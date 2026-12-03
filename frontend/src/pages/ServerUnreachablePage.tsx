import { SERVER_UNREACHABLE_MESSAGE } from "@/api/errors";
import { Button } from "@/components/ui/button";

export function ServerUnreachablePage({
  onReload = () => window.location.reload(),
}: {
  onReload?: () => void;
}) {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-4 bg-background px-4 text-center">
      <h1 className="text-xl leading-7 font-semibold text-fg">
        {SERVER_UNREACHABLE_MESSAGE}
      </h1>
      <Button size="lg" onClick={onReload}>
        Reload
      </Button>
    </main>
  );
}
