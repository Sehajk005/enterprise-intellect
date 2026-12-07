import { Loader2 } from "lucide-react";
import type { DocumentOut } from "@/api/types";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  DELETE_CONFIRM_DESCRIPTION,
  deleteConfirmTitle,
} from "@/lib/adminDocuments";

export interface DeleteDocumentDialogProps {
  /** Open while non-null. */
  document: Pick<DocumentOut, "filename"> | null;
  busy?: boolean;
  /** One sentence in role="alert"; null: nothing. */
  message?: string | null;
  onConfirm(): void;
  onCancel(): void;
  /** Passed to DialogContent so the host can return focus. */
  onCloseAutoFocus?: (event: Event) => void;
}

const SHELL =
  "max-h-[calc(100dvh-32px)] w-full max-w-[calc(100%-32px)] gap-4 overflow-y-auto rounded-[20px] border border-border bg-surface p-6 duration-150 shadow-(--shadow-overlay) ring-0 sm:max-w-[440px]";
const BUTTON = "px-3 pointer-coarse:h-11";
const DANGER =
  "gap-2 bg-danger text-surface hover:bg-danger/90 dark:bg-subtle dark:text-danger dark:hover:bg-subtle/80 disabled:opacity-40";

export function DeleteDocumentDialog({
  document,
  busy = false,
  message = null,
  onConfirm,
  onCancel,
  onCloseAutoFocus,
}: DeleteDocumentDialogProps) {
  return (
    <Dialog
      open={document !== null}
      onOpenChange={(next) => {
        if (next || busy) return;
        onCancel();
      }}
    >
      <DialogContent
        showCloseButton={false}
        onCloseAutoFocus={onCloseAutoFocus}
        className={SHELL}
      >
        <DialogHeader>
          <DialogTitle className="text-xl leading-7 font-semibold text-fg [overflow-wrap:anywhere]">
            {deleteConfirmTitle(document?.filename ?? "")}
          </DialogTitle>
          <DialogDescription className="text-[15px] leading-6 text-muted-foreground [overflow-wrap:anywhere]">
            {DELETE_CONFIRM_DESCRIPTION}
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
