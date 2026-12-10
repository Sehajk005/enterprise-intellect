import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { DELETE_CHAT_DESCRIPTION, DELETE_CHAT_TITLE } from "@/lib/chatHistory";

export interface DeleteChatDialogProps {
  open: boolean;
  busy?: boolean;
  /** One sentence in role="alert"; null: nothing. */
  message?: string | null;
  onConfirm(): void;
  onCancel(): void;
  onCloseAutoFocus?: (event: Event) => void;
}

const SHELL =
  "max-h-[calc(100dvh-32px)] w-full max-w-[calc(100%-32px)] gap-4 overflow-y-auto rounded-[20px] border border-border bg-surface p-6 duration-150 shadow-(--shadow-overlay) ring-0 sm:max-w-[440px]";
const BUTTON = "px-3 pointer-coarse:h-11";
const DANGER =
  "gap-2 bg-danger text-surface hover:bg-danger/90 dark:bg-subtle dark:text-danger dark:hover:bg-subtle/80 disabled:opacity-40";

export function DeleteChatDialog({
  open,
  busy = false,
  message = null,
  onConfirm,
  onCancel,
  onCloseAutoFocus,
}: DeleteChatDialogProps) {
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next || busy) return;
        onCancel();
      }}
    >
      <DialogContent
        showCloseButton={false}
        onCloseAutoFocus={onCloseAutoFocus}
        onEscapeKeyDown={(e) => {
          if (busy) e.preventDefault();
        }}
        onInteractOutside={(e) => {
          if (busy) e.preventDefault();
        }}
        className={SHELL}
      >
        <DialogHeader>
          <DialogTitle className="text-xl leading-7 font-semibold text-fg">
            {DELETE_CHAT_TITLE}
          </DialogTitle>
          <DialogDescription className="text-[15px] leading-6 text-muted-foreground">
            {DELETE_CHAT_DESCRIPTION}
          </DialogDescription>
        </DialogHeader>
        {message !== null && (
          <p
            role="alert"
            className="mt-3 text-sm leading-5 font-medium text-destructive"
          >
            {message}
          </p>
        )}
        <div className="mt-2 flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            size="lg"
            disabled={busy}
            onClick={onCancel}
            className={`${BUTTON} bg-surface text-fg hover:bg-subtle`}
          >
            Cancel
          </Button>
          <Button
            type="button"
            variant="destructive"
            size="lg"
            disabled={busy}
            onClick={onConfirm}
            className={`${BUTTON} ${DANGER}`}
          >
            {busy ? (
              <>
                <Loader2
                  strokeWidth={1.75}
                  aria-hidden="true"
                  className="size-[18px] animate-spin motion-reduce:animate-none"
                />
                Deleting…
              </>
            ) : (
              "Delete"
            )}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
