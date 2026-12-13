import { useRef, useState } from "react";
import { FileText, Loader2 } from "lucide-react";
import { apiClient, type ApiClient } from "@/api/client";
import {
  useDeletePersonalDocument,
  useDocument,
  useRetryPersonalDocument,
} from "@/api/useDocument";
import { Button } from "@/components/ui/button";
import {
  canDeleteFromMenu,
  DELETE_DOCUMENT_LABEL,
  DOCUMENT_PANEL_LABEL,
  failureView,
  isInProgress,
  LOADING_DOCUMENT_MESSAGE,
  RETRY_DOCUMENT_LABEL,
  truncateMiddle,
  uploadErrorMessage,
} from "@/lib/myDocuments";
import { isApiError } from "@/api/errors";
import { DeleteDocumentDialog } from "./DeleteDocumentDialog";
import { DocumentPanelMenu } from "./DocumentPanelMenu";
import { DocumentResults } from "./DocumentResults";
import { StatusBadge } from "./StatusBadge";
import { PANEL_ACTION } from "./styles";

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
  const retrying = useRef(false);
  const deleteButton = useRef<HTMLButtonElement>(null);
  const menuTrigger = useRef<HTMLButtonElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const deleted = useRef(false);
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
            className={PANEL_ACTION}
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
    } catch (err) {
      // A 404 means it is already gone: treated as deleted.
      if (!(isApiError(err) && err.status === 404)) {
        setDeleteError(uploadErrorMessage(err));
        return;
      }
    }
    deleted.current = true;
    setDeleteTarget(null);
  }

  const openDelete = (from: HTMLElement | null) => {
    opener.current = from;
    setDeleteError(null);
    setDeleteTarget({ filename: data.filename });
  };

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
          {canDeleteFromMenu(data.status) && (
            <div className="ml-auto">
              <DocumentPanelMenu
                triggerRef={menuTrigger}
                disabled={del.isPending}
                onDelete={() => openDelete(menuTrigger.current)}
              />
            </div>
          )}
        </div>
        <span role="status" aria-live="polite" className="mt-2 self-start">
          <StatusBadge status={data.status} />
        </span>
      </div>

      <div className="space-y-2">
        <DocumentResults
          key={documentId}
          chatId={chatId}
          documentId={documentId}
          doc={data}
          client={client}
        />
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
              className={PANEL_ACTION}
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
                className={`${PANEL_ACTION} flex-none gap-2`}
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
              onClick={() => openDelete(deleteButton.current)}
              className={`${PANEL_ACTION} flex-none`}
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
          // Cancel returns to whatever opened the dialog; after a delete the opener is gone.
          const target = opener.current;
          const back =
            !deleted.current && target !== null && target.isConnected
              ? target
              : null;
          (back ?? document.getElementById("main"))?.focus();
        }}
      />
    </aside>
  );
}
