import { useId, useRef, useState } from "react";
import { FileText, Loader2 } from "lucide-react";
import { apiClient, type ApiClient } from "@/api/client";
import {
  useDeletePersonalDocument,
  useDocument,
  useRetryPersonalDocument,
} from "@/api/useDocument";
import { Button } from "@/components/ui/button";
import {
  DELETE_DOCUMENT_LABEL,
  DOCUMENT_PANEL_LABEL,
  failureView,
  GENERATE_KEY_POINTS_LABEL,
  GENERATE_SUMMARY_LABEL,
  isInProgress,
  LOADING_DOCUMENT_MESSAGE,
  PREPARING_DOCUMENT_MESSAGE,
  RETRY_DOCUMENT_LABEL,
  truncateMiddle,
  uploadErrorMessage,
} from "@/lib/myDocuments";
import { isApiError } from "@/api/errors";
import { DeleteDocumentDialog } from "./DeleteDocumentDialog";
import { StatusBadge } from "./StatusBadge";

const ACTION =
  "min-w-0 flex-1 h-auto min-h-9 whitespace-normal bg-surface px-3 py-2 text-sm leading-5 font-medium text-fg hover:bg-subtle disabled:opacity-40 pointer-coarse:min-h-11";

const GENERATE_LABELS = [GENERATE_SUMMARY_LABEL, GENERATE_KEY_POINTS_LABEL];

export function DocumentPanel({
  chatId,
  documentId,
  client = apiClient,
}: {
  chatId: string;
  documentId: string;
  client?: ApiClient;
}) {
  const doc = useDocument(documentId, client);
  const retry = useRetryPersonalDocument(client);
  const del = useDeletePersonalDocument(client);
  const captionId = useId();
  const retrying = useRef(false);
  const deleteButton = useRef<HTMLButtonElement>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<{ filename: string } | null>(
    null,
  );
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const shell =
    "flex h-full w-[360px] shrink-0 flex-col gap-4 overflow-y-auto border-l border-border bg-surface p-4";

  const data = doc.data;
  if (data === undefined) {
    if (doc.isError) {
      return (
        <aside aria-label={DOCUMENT_PANEL_LABEL} className={shell}>
          <p
            role="alert"
            className="text-[12.5px] leading-[18px] text-danger [overflow-wrap:anywhere]"
          >
            {uploadErrorMessage(doc.error)}
          </p>
          <Button
            type="button"
            variant="outline"
            size="lg"
            onClick={() => void doc.refetch()}
            className={ACTION}
          >
            Try again
          </Button>
        </aside>
      );
    }
    return (
      <aside aria-label={DOCUMENT_PANEL_LABEL} className={shell}>
        <span role="status" className="sr-only">
          {LOADING_DOCUMENT_MESSAGE}
        </span>
        <div className="space-y-2">
          <div className="h-4 w-3/4 rounded-[6px] bg-subtle motion-safe:animate-pulse" />
          <div className="h-4 w-1/2 rounded-[6px] bg-subtle motion-safe:animate-pulse" />
        </div>
      </aside>
    );
  }

  const inProgress = isInProgress(data.status);
  const ready = data.status === "ready";
  const staleError = doc.isError && inProgress;

  async function onRetry() {
    if (retrying.current) return;
    retrying.current = true;
    setActionError(null);
    try {
      await retry.mutateAsync(documentId);
    } catch (err) {
      setActionError(uploadErrorMessage(err));
    } finally {
      retrying.current = false;
    }
  }

  async function onConfirmDelete() {
    setDeleteError(null);
    try {
      await del.mutateAsync({ documentId, chatId });
      setDeleteTarget(null);
    } catch (err) {
      if (isApiError(err) && err.status === 404) {
        setDeleteTarget(null);
        return;
      }
      setDeleteError(uploadErrorMessage(err));
    }
  }

  const view =
    data.status === "failed" ? failureView(data.error_message) : null;

  return (
    <aside aria-label={DOCUMENT_PANEL_LABEL} className={shell}>
      <div className="flex flex-col">
        <div className="flex items-center gap-2">
          <FileText
            size={18}
            strokeWidth={1.75}
            aria-hidden="true"
            className="shrink-0 text-fg-muted"
          />
          <h2
            title={data.filename}
            className="min-w-0 text-base leading-6 font-semibold text-fg [overflow-wrap:anywhere]"
          >
            {truncateMiddle(data.filename)}
          </h2>
        </div>
        <span role="status" aria-live="polite" className="mt-2 self-start">
          <StatusBadge status={data.status} />
        </span>
      </div>

      <div className="space-y-2">
        <div className="flex gap-2">
          {GENERATE_LABELS.map((label) => (
            <Button
              key={label}
              type="button"
              variant="outline"
              size="lg"
              disabled={!ready}
              aria-describedby={inProgress ? captionId : undefined}
              className={ACTION}
            >
              {label}
            </Button>
          ))}
        </div>
        {inProgress && (
          <p
            id={captionId}
            className="text-[12.5px] leading-[18px] text-warning"
          >
            {PREPARING_DOCUMENT_MESSAGE}
          </p>
        )}
        {staleError && (
          <div className="space-y-2">
            <p
              role="alert"
              className="text-[12.5px] leading-[18px] text-danger [overflow-wrap:anywhere]"
            >
              {uploadErrorMessage(doc.error)}
            </p>
            <Button
              type="button"
              variant="outline"
              size="lg"
              onClick={() => void doc.refetch()}
              className={ACTION}
            >
              Try again
            </Button>
          </div>
        )}
      </div>

      {view !== null && (
        <div>
          <div
            data-failed=""
            className="flex flex-col gap-2 rounded-[10px] bg-danger/10 p-3 text-danger"
          >
            <p className="text-sm leading-5 font-medium [overflow-wrap:anywhere]">
              {view.title}
            </p>
            {view.reason !== null && (
              <p className="text-[12.5px] leading-[18px] [overflow-wrap:anywhere]">
                {view.reason}
              </p>
            )}
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            {view.canRetry && (
              <Button
                type="button"
                variant="outline"
                size="lg"
                disabled={retry.isPending}
                aria-busy={retry.isPending ? "true" : undefined}
                onClick={() => void onRetry()}
                className={`${ACTION} flex-none gap-2`}
              >
                {retry.isPending && (
                  <Loader2
                    strokeWidth={1.75}
                    aria-hidden="true"
                    className="size-[18px] animate-spin motion-reduce:animate-none"
                  />
                )}
                {RETRY_DOCUMENT_LABEL}
              </Button>
            )}
            <Button
              type="button"
              variant="outline"
              size="lg"
              ref={deleteButton}
              onClick={() => {
                setDeleteError(null);
                setDeleteTarget({ filename: data.filename });
              }}
              className={`${ACTION} flex-none`}
            >
              {DELETE_DOCUMENT_LABEL}
            </Button>
          </div>
          {actionError !== null && (
            <p
              role="alert"
              className="mt-3 text-[12.5px] leading-[18px] text-danger [overflow-wrap:anywhere]"
            >
              {actionError}
            </p>
          )}
        </div>
      )}

      <DeleteDocumentDialog
        document={deleteTarget}
        busy={del.isPending}
        message={deleteError}
        onConfirm={() => void onConfirmDelete()}
        onCancel={() => setDeleteTarget(null)}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          // Cancel returns to the Delete button; after a delete the opener is gone.
          (deleteButton.current ?? document.getElementById("main"))?.focus();
        }}
      />
    </aside>
  );
}
