import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";

interface SubmitButtonProps {
  submitting: boolean;
  idleLabel: string;
  busyLabel: string;
}

export function SubmitButton({
  submitting,
  idleLabel,
  busyLabel,
}: SubmitButtonProps) {
  return (
    <Button
      type="submit"
      size="lg"
      disabled={submitting}
      className="mt-2 w-full gap-2 disabled:opacity-40 pointer-coarse:h-11"
    >
      {submitting ? (
        <>
          <Loader2
            size={18}
            strokeWidth={1.75}
            aria-hidden="true"
            className="animate-spin motion-reduce:animate-none"
          />
          {busyLabel}
        </>
      ) : (
        idleLabel
      )}
    </Button>
  );
}
