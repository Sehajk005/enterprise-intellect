import { useRef, useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import { isApiError } from "@/api/errors";
import { FormField } from "@/components/auth/FormField";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  PASSKEY_HINT,
  passkeyErrorMessage,
  validatePasskey,
  type PasskeyField,
  type PasskeyMode,
} from "@/auth/passkey";
import type { FieldErrors } from "@/auth/validation";

export interface PasskeyDialogProps {
  open: boolean;
  mode: PasskeyMode;
  /** Rejects with the error to show; resolves when the dialog may close. */
  onSubmit(passkey: string): Promise<void>;
  onCancel(): void;
}

interface ShownError {
  message: string;
  locked: boolean;
}

export function PasskeyDialog({
  open,
  mode,
  onSubmit,
  onCancel,
}: PasskeyDialogProps) {
  const [error, setError] = useState<ShownError | null>(null);
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  const [wasOpen, setWasOpen] = useState(open);

  // A fresh dialog every time it opens (the form below remounts with the content).
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setError(null);
  }

  const isSet = mode === "set";

  const run = async (passkey: string) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setError(null);
    try {
      await onSubmit(passkey);
    } catch (err) {
      setError({
        message: passkeyErrorMessage(err),
        locked: isApiError(err) && err.code === "admin_locked",
      });
    } finally {
      running.current = false;
      setBusy(false);
    }
  };

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next && !running.current) onCancel();
      }}
    >
      <DialogContent
        showCloseButton={false}
        aria-describedby={undefined}
        onCloseAutoFocus={(e) => {
          // The dialog opens from a menu item that is gone by now; send focus to the menu trigger.
          const trigger = document.querySelector<HTMLElement>(
            "[data-account-menu-trigger]",
          );
          if (trigger) {
            e.preventDefault();
            trigger.focus();
          }
        }}
        className="max-w-[calc(100%-32px)] gap-4 rounded-[20px] border border-border bg-surface p-6 shadow-(--shadow-overlay) ring-0 sm:max-w-[440px]"
      >
        <DialogHeader>
          <DialogTitle className="text-xl leading-7 font-semibold text-fg">
            {isSet ? "Set your admin passkey" : "Enter admin passkey"}
          </DialogTitle>
        </DialogHeader>
        {/* key: a mode switch clears the typed values but keeps the message that explains it. */}
        <PasskeyForm
          key={mode}
          mode={mode}
          busy={busy}
          error={error}
          onValid={run}
          onCancel={onCancel}
        />
      </DialogContent>
    </Dialog>
  );
}

interface FormProps {
  mode: PasskeyMode;
  busy: boolean;
  error: ShownError | null;
  onValid(passkey: string): Promise<void>;
  onCancel(): void;
}

function PasskeyForm({ mode, busy, error, onValid, onCancel }: FormProps) {
  const [passkey, setPasskey] = useState("");
  const [confirm, setConfirm] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors<PasskeyField>>({});

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const errors = validatePasskey(mode, { passkey, confirm });
    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) return;
    await onValid(passkey);
  };

  const isSet = mode === "set";
  const idleLabel = isSet ? "Set passkey" : "Unlock";
  const busyLabel = isSet ? "Setting passkey…" : "Unlocking…";

  return (
    <form noValidate onSubmit={(e) => void submit(e)}>
      <div className="flex flex-col gap-4">
        <FormField
          id="admin-passkey"
          label="Passkey"
          type="password"
          value={passkey}
          onChange={setPasskey}
          autoComplete={isSet ? "new-password" : "current-password"}
          error={fieldErrors.passkey}
          hint={isSet ? PASSKEY_HINT : undefined}
          disabled={busy}
        />
        {isSet && (
          <FormField
            id="admin-passkey-confirm"
            label="Confirm passkey"
            type="password"
            value={confirm}
            onChange={setConfirm}
            autoComplete="new-password"
            error={fieldErrors.confirm}
            disabled={busy}
          />
        )}
      </div>
      {error && (
        <p
          role="alert"
          className={`mt-3 text-sm leading-5 font-medium ${error.locked ? "text-warning" : "text-destructive"}`}
        >
          {error.message}
        </p>
      )}
      <div className="mt-6 flex justify-end gap-2">
        <Button
          type="button"
          variant="outline"
          size="lg"
          disabled={busy}
          onClick={onCancel}
          className="bg-surface px-3 text-fg hover:bg-subtle pointer-coarse:h-11"
        >
          Cancel
        </Button>
        <Button
          type="submit"
          size="lg"
          disabled={busy}
          className="gap-2 px-3 disabled:opacity-40 pointer-coarse:h-11"
        >
          {busy ? (
            <>
              <Loader2
                strokeWidth={1.75}
                aria-hidden="true"
                className="size-[18px] animate-spin motion-reduce:animate-none"
              />
              {busyLabel}
            </>
          ) : (
            idleLabel
          )}
        </Button>
      </div>
    </form>
  );
}
