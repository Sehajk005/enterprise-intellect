import { useRef, useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";
import { apiClient, type ApiClient } from "@/api/client";
import { isApiError } from "@/api/errors";
import type {
  AdminUploadInput,
  DocumentOut,
  DuplicateConflict,
  KbCategory,
} from "@/api/types";
import { useUploadAdminDocument } from "@/api/useUploadAdminDocument";
import {
  DuplicateDialog,
  type DuplicateChoice,
} from "@/components/documents/DuplicateDialog";
import { parseDuplicateConflict } from "@/lib/duplicates";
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { KB_CATEGORIES, actionErrorMessage } from "@/lib/adminDocuments";
import {
  CATEGORY_REQUIRED_MESSAGE,
  FILE_REQUIRED_MESSAGE,
  UPLOAD_ACCEPT,
  UPLOAD_LIMITS_HINT,
  checkUploadFile,
} from "@/lib/uploads";

/** Marks the title-row Upload button in AdminDocumentTable (focus returns there on close). */
const UPLOAD_TRIGGER_ATTR = "data-upload-trigger";

const CONTROL =
  "h-10 w-full px-3 text-[15px] leading-6 rounded-[10px] pointer-coarse:h-11";
const OPTION = "min-h-9 rounded-[10px] px-2 py-2 text-sm leading-5 font-medium";
const POPUP =
  "rounded-[10px] border border-border p-1 shadow-(--shadow-overlay)";
const LABEL = "leading-5";
const CAPTION = "text-[12.5px] leading-[18px]";

/** null: show nothing inline (a 403 reopens the passkey dialog). */
function uploadErrorMessage(err: unknown): string | null {
  if (
    isApiError(err) &&
    err.code === "validation_error" &&
    Array.isArray(err.details.fields)
  ) {
    const f = (err.details.fields as unknown[]).find(
      (x): x is { field: string; message: string } =>
        typeof x === "object" &&
        x !== null &&
        (x as Record<string, unknown>).field === "new_filename" &&
        typeof (x as Record<string, unknown>).message === "string",
    );
    if (f) return f.message;
  }
  return actionErrorMessage(err);
}

interface PendingConflict {
  /** The first send without onConflict / newFilename. */
  base: AdminUploadInput;
  conflict: DuplicateConflict;
}

export interface UploadDocumentDialogProps {
  open: boolean;
  onOpenChange(open: boolean): void;
  client?: ApiClient;
  /** Non-null: replace mode, pre-set to this row. */
  replaceTarget?: DocumentOut | null;
}

export function UploadDocumentDialog({
  open,
  onOpenChange,
  client = apiClient,
  replaceTarget = null,
}: UploadDocumentDialogProps) {
  const mutation = useUploadAdminDocument(client);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const running = useRef(false);
  const [wasOpen, setWasOpen] = useState(open);
  const openerRef = useRef<HTMLElement | null>(null);

  const [pending, setPending] = useState<PendingConflict | null>(null);
  const [dupMessage, setDupMessage] = useState<string | null>(null);

  const clearConflict = () => {
    setPending(null);
    setDupMessage(null);
  };

  // A fresh dialog every time it opens (the form below remounts with the content).
  if (open !== wasOpen) {
    setWasOpen(open);
    clearConflict();
    if (open) setFormError(null);
  }

  const run = async (input: AdminUploadInput) => {
    if (running.current) return;
    running.current = true;
    setBusy(true);
    setFormError(null);
    try {
      await mutation.mutateAsync(input);
      clearConflict();
      onOpenChange(false);
    } catch (err) {
      const dup = parseDuplicateConflict(err);
      if (dup) {
        const base: AdminUploadInput = {
          file: input.file,
          category: input.category,
          effectiveDate: input.effectiveDate,
          filename: input.filename,
        };
        setPending({ base, conflict: dup });
        setDupMessage(input.onConflict && isApiError(err) ? err.message : null);
        setFormError(null);
      } else if (pending !== null) {
        setDupMessage(uploadErrorMessage(err));
      } else {
        setFormError(uploadErrorMessage(err));
      }
    } finally {
      running.current = false;
      setBusy(false);
    }
  };

  const returnFocus = (e: Event) => {
    // Return focus to the opener while it still exists; otherwise (empty-state
    // button gone after a successful upload) send focus to the title-row button.
    const opener = openerRef.current;
    const rowButton =
      replaceTarget === null
        ? null
        : document.querySelector<HTMLElement>(
            `[data-row-actions="${CSS.escape(replaceTarget.id)}"]`,
          );
    const trigger = opener?.isConnected
      ? opener
      : rowButton?.isConnected
        ? rowButton
        : document.querySelector<HTMLElement>(`[${UPLOAD_TRIGGER_ATTR}]`);
    if (trigger) {
      e.preventDefault();
      trigger.focus();
    }
  };

  const resolve = (choice: DuplicateChoice) => {
    if (!pending) return;
    void run({
      ...pending.base,
      onConflict: choice.action,
      newFilename:
        choice.action === "keep_both" ? choice.newFilename : undefined,
    });
  };

  const cancelDuplicate = () => {
    if (running.current) return;
    clearConflict();
    onOpenChange(false);
  };

  return (
    <>
      <DuplicateDialog
        conflict={open ? (pending?.conflict ?? null) : null}
        message={dupMessage}
        busy={busy}
        onResolve={resolve}
        onCancel={cancelDuplicate}
        onCloseAutoFocus={returnFocus}
      />
      <Dialog
        open={open && pending === null}
        onOpenChange={(next) => {
          if (!next && running.current) return;
          onOpenChange(next);
        }}
      >
        <DialogContent
          showCloseButton={false}
          {...(replaceTarget === null ? { "aria-describedby": undefined } : {})}
          onOpenAutoFocus={() => {
            // Runs before Radix moves focus into the dialog, so activeElement is the opener.
            openerRef.current = document.activeElement as HTMLElement | null;
          }}
          onCloseAutoFocus={returnFocus}
          className="max-h-[calc(100dvh-32px)] w-full max-w-[calc(100%-32px)] gap-4 overflow-y-auto rounded-[20px] border border-border bg-surface p-6 shadow-(--shadow-overlay) ring-0 sm:max-w-[440px]"
        >
          <DialogHeader>
            <DialogTitle className="text-xl leading-7 font-semibold text-fg">
              {replaceTarget === null ? "Upload document" : "Replace document"}
            </DialogTitle>
            {replaceTarget !== null && (
              <DialogDescription className="text-[15px] leading-6 text-muted-foreground [overflow-wrap:anywhere]">
                Replacing {replaceTarget.filename} (v{replaceTarget.version}).
              </DialogDescription>
            )}
          </DialogHeader>
          <UploadForm
            busy={busy}
            formError={formError}
            replaceTarget={replaceTarget}
            onValid={run}
            onCancel={() => onOpenChange(false)}
          />
        </DialogContent>
      </Dialog>
    </>
  );
}

interface FormProps {
  busy: boolean;
  formError: string | null;
  replaceTarget: DocumentOut | null;
  onValid(input: AdminUploadInput): Promise<void>;
  onCancel(): void;
}

function UploadForm({
  busy,
  formError,
  replaceTarget,
  onValid,
  onCancel,
}: FormProps) {
  const [file, setFile] = useState<File | null>(null);
  const [category, setCategory] = useState<KbCategory | undefined>(() =>
    KB_CATEGORIES.find((c) => c === replaceTarget?.category),
  );
  const [effectiveDate, setEffectiveDate] = useState(
    replaceTarget?.effective_date ?? "",
  );
  const [errors, setErrors] = useState<{ file?: string; category?: string }>(
    {},
  );
  const fileRef = useRef<HTMLInputElement>(null);
  const categoryRef = useRef<HTMLButtonElement>(null);

  const onPick = (input: HTMLInputElement) => {
    const picked = input.files?.[0];
    if (!picked) {
      setFile(null);
      setErrors((e) => ({ ...e, file: undefined }));
      return;
    }
    const message = checkUploadFile(picked);
    if (message) {
      setFile(null);
      setErrors((e) => ({ ...e, file: message }));
      // Reset so picking the same file again fires `change` again.
      input.value = "";
      return;
    }
    setFile(picked);
    setErrors((e) => ({ ...e, file: undefined }));
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const next: { file?: string; category?: string } = {};
    if (file === null) next.file = errors.file ?? FILE_REQUIRED_MESSAGE;
    else {
      const message = checkUploadFile(file);
      if (message) next.file = message;
    }
    if (category === undefined) next.category = CATEGORY_REQUIRED_MESSAGE;
    setErrors(next);
    if (next.file) {
      fileRef.current?.focus();
      return;
    }
    if (next.category || file === null || category === undefined) {
      categoryRef.current?.focus();
      return;
    }
    const input: AdminUploadInput = {
      file,
      category,
      effectiveDate: effectiveDate || undefined,
    };
    await onValid(
      replaceTarget === null
        ? input
        : { ...input, onConflict: "replace", filename: replaceTarget.filename },
    );
  };

  const submitLabel =
    replaceTarget === null ? "Upload document" : "Replace document";
  const fileDescribedBy = [
    "upload-file-hint",
    errors.file && "upload-file-error",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <form noValidate aria-label={submitLabel} onSubmit={(e) => void submit(e)}>
      <div className="flex flex-col gap-4">
        <div className="flex flex-col gap-2">
          <Label htmlFor="upload-file" className={LABEL}>
            File
          </Label>
          <div className="flex flex-col gap-1">
            <Input
              id="upload-file"
              ref={fileRef}
              type="file"
              accept={UPLOAD_ACCEPT}
              disabled={busy}
              aria-required="true"
              aria-invalid={!!errors.file}
              aria-describedby={fileDescribedBy}
              onChange={(e) => onPick(e.target)}
              className={`${CONTROL} py-1 file:mr-3 file:text-sm file:font-medium file:text-fg`}
            />
            <p
              id="upload-file-hint"
              className={`${CAPTION} text-muted-foreground`}
            >
              {UPLOAD_LIMITS_HINT}
            </p>
            {errors.file && (
              <p
                id="upload-file-error"
                className={`${CAPTION} text-destructive`}
              >
                {errors.file}
              </p>
            )}
          </div>
        </div>

        <div className="flex flex-col gap-2">
          <Label htmlFor="upload-category" className={LABEL}>
            Category
          </Label>
          <div className="flex flex-col gap-1">
            <Select
              value={category ?? ""}
              disabled={busy}
              onValueChange={(v) => {
                setCategory(v as KbCategory);
                setErrors((er) => ({ ...er, category: undefined }));
              }}
            >
              <SelectTrigger
                id="upload-category"
                ref={categoryRef}
                aria-required="true"
                aria-invalid={!!errors.category}
                aria-describedby={
                  errors.category ? "upload-category-error" : undefined
                }
                className={`${CONTROL} gap-2`}
              >
                <SelectValue placeholder="Select a category" />
              </SelectTrigger>
              <SelectContent className={POPUP}>
                {KB_CATEGORIES.map((c) => (
                  <SelectItem key={c} value={c} className={OPTION}>
                    {c}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {errors.category && (
              <p
                id="upload-category-error"
                className={`${CAPTION} text-destructive`}
              >
                {errors.category}
              </p>
            )}
          </div>
        </div>

        <div className="flex flex-col gap-2">
          <Label htmlFor="upload-effective-date" className={LABEL}>
            Effective date{" "}
            <span className="text-muted-foreground">(optional)</span>
          </Label>
          <Input
            id="upload-effective-date"
            type="date"
            value={effectiveDate}
            disabled={busy}
            onChange={(e) => setEffectiveDate(e.target.value)}
            className={CONTROL}
          />
        </div>
      </div>

      {formError !== null && (
        <p
          role="alert"
          className="mt-3 text-sm leading-5 font-medium text-destructive"
        >
          {formError}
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
          className="gap-2 px-3 hover:bg-primary-hover disabled:opacity-40 pointer-coarse:h-11"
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
            submitLabel
          )}
        </Button>
      </div>
    </form>
  );
}
