import { useRef, useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import type { DuplicateConflict } from "@/api/types";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";

export const DUPLICATE_NAME_REQUIRED_MESSAGE = "Enter a file name";

export type DuplicateChoice =
  { action: "replace" } | { action: "keep_both"; newFilename: string };

export interface DuplicateDialogProps {
  /** Open while non-null. A new object (a new 409) resets the choice and the name. */
  conflict: DuplicateConflict | null;
  /** One sentence shown in role="alert" (refused re-send, network/5xx). null: nothing. */
  message?: string | null;
  busy?: boolean;
  onResolve(choice: DuplicateChoice): void;
  onCancel(): void;
  /** Passed to DialogContent so the host can return focus to its opener. */
  onCloseAutoFocus?: (event: Event) => void;
}

type Pick = "replace" | "keep_both" | null;

function initialPick(c: DuplicateConflict | null): Pick {
  if (!c || c.kind !== "duplicate_name") return null;
  const resolving = c.allowed_actions.filter((a) => a !== "cancel");
  if (resolving.length === 1) return resolving[0] as Pick;
  return null;
}

const SHELL =
  "max-h-[calc(100dvh-32px)] w-full max-w-[calc(100%-32px)] gap-4 overflow-y-auto rounded-[20px] border border-border bg-surface p-6 shadow-(--shadow-overlay) ring-0 sm:max-w-[440px]";
const TITLE =
  "text-xl leading-7 font-semibold text-fg [overflow-wrap:anywhere]";
const BUTTON = "px-3 pointer-coarse:h-11";
const OPTION_ROW = "flex min-h-9 items-center gap-3 pointer-coarse:min-h-11";
const RADIO = "dark:bg-transparent dark:data-checked:bg-primary";
const LABEL = "text-sm leading-5 font-medium text-fg";

function ActionOption({
  value,
  id,
  label,
}: {
  value: string;
  id: string;
  label: string;
}) {
  return (
    <div className={OPTION_ROW}>
      <RadioGroupItem value={value} id={id} className={RADIO} />
      <Label htmlFor={id} className={LABEL}>
        {label}
      </Label>
    </div>
  );
}

export function DuplicateDialog({
  conflict,
  message = null,
  busy = false,
  onResolve,
  onCancel,
  onCloseAutoFocus,
}: DuplicateDialogProps) {
  const [seen, setSeen] = useState<DuplicateConflict | null>(conflict);
  const [pick, setPick] = useState<Pick>(() => initialPick(conflict));
  const [name, setName] = useState(conflict?.suggested_filename ?? "");
  const [nameError, setNameError] = useState(false);
  const nameRef = useRef<HTMLInputElement>(null);

  // State from props: a new conflict object resets the choice and the name.
  if (conflict !== seen) {
    setSeen(conflict);
    setPick(initialPick(conflict));
    setName(conflict?.suggested_filename ?? "");
    setNameError(false);
  }

  if (!conflict) return null;

  const identical = conflict.kind === "duplicate_identical";
  const title = identical
    ? "This exact file is already uploaded"
    : `A file named ${conflict.existing.filename} already exists`;
  const allows = (a: "replace" | "keep_both") =>
    conflict.allowed_actions.includes(a);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (busy || pick === null) return;
    if (pick === "replace") {
      onResolve({ action: "replace" });
      return;
    }
    const trimmed = name.trim();
    if (!trimmed) {
      setNameError(true);
      nameRef.current?.focus();
      return;
    }
    onResolve({ action: "keep_both", newFilename: trimmed });
  };

  const alert = message !== null && message !== undefined && (
    <p
      role="alert"
      className="mt-3 text-sm leading-5 font-medium text-destructive"
    >
      {message}
    </p>
  );

  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (next || busy) return;
        onCancel();
      }}
    >
      <DialogContent
        showCloseButton={false}
        {...(identical ? {} : { "aria-describedby": undefined })}
        onCloseAutoFocus={onCloseAutoFocus}
        className={SHELL}
      >
        {identical ? (
          <>
            <DialogHeader>
              <DialogTitle className={TITLE}>{title}</DialogTitle>
              <DialogDescription className="text-[15px] leading-6 text-muted-foreground [overflow-wrap:anywhere]">
                Already uploaded as {conflict.existing.filename}.
              </DialogDescription>
            </DialogHeader>
            <div className="mt-2 flex justify-end gap-2">
              <Button
                type="button"
                variant="outline"
                size="lg"
                onClick={onCancel}
                className={`${BUTTON} bg-surface text-fg hover:bg-subtle`}
              >
                Cancel
              </Button>
            </div>
          </>
        ) : (
          <>
            <DialogHeader>
              <DialogTitle className={TITLE}>{title}</DialogTitle>
            </DialogHeader>
            <form noValidate aria-label={title} onSubmit={submit}>
              <RadioGroup
                aria-label="Choose an action"
                value={pick ?? ""}
                disabled={busy}
                onValueChange={(v) => {
                  setPick(v as Pick);
                  setNameError(false);
                }}
                className="gap-3"
              >
                {allows("replace") && (
                  <ActionOption
                    value="replace"
                    id="duplicate-replace"
                    label="Replace"
                  />
                )}
                {allows("keep_both") && (
                  <ActionOption
                    value="keep_both"
                    id="duplicate-keep-both"
                    label="Keep both"
                  />
                )}
              </RadioGroup>

              {pick === "keep_both" && (
                <div className="mt-4 flex flex-col gap-2">
                  <Label htmlFor="duplicate-new-filename" className={LABEL}>
                    New file name
                  </Label>
                  <div className="flex flex-col gap-1">
                    <Input
                      id="duplicate-new-filename"
                      maxLength={255}
                      ref={nameRef}
                      value={name}
                      disabled={busy}
                      aria-invalid={nameError}
                      aria-describedby={
                        nameError ? "duplicate-new-filename-error" : undefined
                      }
                      onChange={(e) => {
                        setName(e.target.value);
                        setNameError(false);
                      }}
                      className="h-10 w-full rounded-[10px] px-3 text-[15px] leading-6 pointer-coarse:h-11"
                    />
                    {nameError && (
                      <p
                        id="duplicate-new-filename-error"
                        className="text-[12.5px] leading-[18px] text-destructive"
                      >
                        {DUPLICATE_NAME_REQUIRED_MESSAGE}
                      </p>
                    )}
                  </div>
                </div>
              )}

              {alert}

              <div className="mt-6 flex justify-end gap-2">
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
                  type="submit"
                  size="lg"
                  disabled={busy || pick === null}
                  className={`${BUTTON} gap-2 hover:bg-primary-hover disabled:opacity-40`}
                >
                  {busy ? (
                    <>
                      <Loader2
                        strokeWidth={1.75}
                        aria-hidden="true"
                        className="size-[18px] animate-spin motion-reduce:animate-none"
                      />
                      Uploading…
                    </>
                  ) : (
                    "Continue"
                  )}
                </Button>
              </div>
            </form>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
