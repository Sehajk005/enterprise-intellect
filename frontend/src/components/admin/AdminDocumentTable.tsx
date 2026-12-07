import { useEffect, useRef, useState } from "react";
import { Upload } from "lucide-react";
import { ICON_PROPS } from "@/lib/icons";
import { ADMIN_DOCS_PAGE_SIZE } from "@/api/admin";
import { apiClient, type ApiClient } from "@/api/client";
import type { DocumentOut, DocumentStatus, KbCategory } from "@/api/types";
import { useAdminDocuments } from "@/api/useAdminDocuments";
import {
  useDeleteAdminDocument,
  useRetryAdminDocument,
} from "@/api/useAdminDocumentActions";
import { AdminDocumentRowActions } from "@/components/admin/AdminDocumentRowActions";
import { DeleteDocumentDialog } from "@/components/documents/DeleteDocumentDialog";
import { StatusBadge } from "@/components/documents/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  CLEAR_FILTERS_LABEL,
  DOCUMENT_STATUSES,
  EMPTY_LIST_MESSAGE,
  KB_CATEGORIES,
  LOADING_MESSAGE,
  NO_MATCH_MESSAGE,
  SEARCH_DEBOUNCE_MS,
  STATUS_LABELS,
  actionErrorMessage,
  adminDocumentsErrorMessage,
  formatUploadDate,
  hasActiveFilters,
  updatingLabel,
  updatingToVersion,
} from "@/lib/adminDocuments";

const ALL = "all";
const COLUMNS = [
  "File",
  "Category",
  "Uploaded by",
  "Date",
  "Status",
  "Version",
] as const;
const COLUMN_COUNT = COLUMNS.length + 1; // plus the Actions column

const CONTROL =
  "h-9 rounded-[10px] px-3 text-[15px] leading-6 pointer-coarse:h-11";
const OPTION = "min-h-9 rounded-[10px] px-2 py-2 text-sm leading-5 font-medium";
const POPUP =
  "rounded-[10px] border border-border p-1 shadow-(--shadow-overlay)";
const HEAD = "h-9 px-4 text-[12.5px] leading-[18px] font-normal text-fg-muted";
const CELL = "h-12 px-4 text-[15px] leading-6 text-fg";

interface FilterSelectProps<T extends string> {
  label: string;
  allLabel: string;
  value: T | undefined;
  options: readonly { value: T; label: string }[];
  onChange: (value: T | undefined) => void;
}

/** A select with a leading "all" option; `undefined` means no filter. */
function FilterSelect<T extends string>({
  label,
  allLabel,
  value,
  options,
  onChange,
}: FilterSelectProps<T>) {
  return (
    <Select
      value={value ?? ALL}
      onValueChange={(v) => onChange(v === ALL ? undefined : (v as T))}
    >
      <SelectTrigger
        aria-label={label}
        className={`${CONTROL} w-auto min-w-[160px]`}
      >
        <SelectValue />
      </SelectTrigger>
      <SelectContent className={POPUP}>
        <SelectItem value={ALL} className={OPTION}>
          {allLabel}
        </SelectItem>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value} className={OPTION}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

interface ErrorBannerProps {
  message: string;
  actionLabel: string;
  onAction: () => void;
}

/** A role="alert" sentence with one outline button (retry the load, or dismiss). */
function ErrorBanner({ message, actionLabel, onAction }: ErrorBannerProps) {
  return (
    <div
      role="alert"
      className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-[10px] bg-danger/10 px-4 py-3 text-[15px] leading-6 text-danger"
    >
      <span>{message}</span>
      <Button
        type="button"
        variant="outline"
        size="lg"
        onClick={onAction}
        className="bg-surface px-3 pointer-coarse:h-11"
      >
        {actionLabel}
      </Button>
    </div>
  );
}

/** "Updating to v2" under a row's badge while a newer version is in flight. */
function UpdatingCaption({ version }: { version: number | null }) {
  if (version === null) return null;
  return (
    <span className="text-[12.5px] leading-[18px] text-fg-muted">
      {updatingLabel(version)}
    </span>
  );
}

/** Read-only KB document list: filters, table, empty states, error alert, pager. */
export function AdminDocumentTable({
  client = apiClient,
  onUpload,
  onReplace,
}: {
  client?: ApiClient;
  onUpload?: () => void;
  onReplace?: (doc: DocumentOut) => void;
}) {
  const [searchText, setSearchText] = useState("");
  const [q, setQ] = useState("");
  const [category, setCategory] = useState<KbCategory | undefined>();
  const [status, setStatus] = useState<DocumentStatus | undefined>();
  const [page, setPage] = useState(1);

  const retry = useRetryAdminDocument(client);
  const del = useDeleteAdminDocument(client);
  const [retrying, setRetrying] = useState<ReadonlySet<string>>(new Set());
  const [actionError, setActionError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<DocumentOut | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [deleteMessage, setDeleteMessage] = useState<string | null>(null);
  const deleting = useRef(false);
  const retryingRef = useRef<Set<string>>(new Set());
  const lastDeleteId = useRef<string | null>(null);

  useEffect(() => {
    if (searchText === q) return;
    const timer = setTimeout(() => {
      setQ(searchText);
      setPage(1);
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [searchText, q]);

  const filters = { q: q.trim() || undefined, category, status, page };
  const query = useAdminDocuments(filters, client);
  const data = query.data;
  const errorMessage = query.isError
    ? adminDocumentsErrorMessage(query.error)
    : null;
  const filtered = hasActiveFilters(filters);

  function clearFilters() {
    setSearchText("");
    setQ("");
    setCategory(undefined);
    setStatus(undefined);
    setPage(1);
  }

  async function onRetry(d: DocumentOut) {
    if (retryingRef.current.has(d.id)) return;
    retryingRef.current.add(d.id);
    setActionError(null);
    setRetrying(new Set(retryingRef.current));
    try {
      await retry.mutateAsync(d.id);
    } catch (err) {
      setActionError(actionErrorMessage(err));
    } finally {
      retryingRef.current.delete(d.id);
      setRetrying(new Set(retryingRef.current));
    }
  }

  function onDelete(d: DocumentOut) {
    setActionError(null);
    setDeleteMessage(null);
    lastDeleteId.current = d.id;
    setDeleteTarget(d);
  }

  async function confirmDelete() {
    if (deleting.current || deleteTarget === null) return;
    deleting.current = true;
    setDeleteBusy(true);
    try {
      await del.mutateAsync(deleteTarget.id);
      setDeleteTarget(null);
    } catch (err) {
      setDeleteMessage(actionErrorMessage(err));
    } finally {
      deleting.current = false;
      setDeleteBusy(false);
    }
  }

  function cancelDelete() {
    if (deleting.current) return;
    setDeleteTarget(null);
    setDeleteMessage(null);
  }

  // The row's menu button while the row exists; otherwise (row deleted) the title-row Upload button.
  function returnFocusAfterDelete(e: Event) {
    const id = lastDeleteId.current;
    const rowButton =
      id === null
        ? null
        : document.querySelector<HTMLElement>(
            `[data-row-actions="${CSS.escape(id)}"]`,
          );
    const target =
      rowButton?.isConnected === true
        ? rowButton
        : document.querySelector<HTMLElement>("[data-upload-trigger]");
    if (target) {
      e.preventDefault();
      target.focus();
    }
  }

  const pages = data ? Math.ceil(data.total / ADMIN_DOCS_PAGE_SIZE) : 0;

  return (
    <div>
      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Input
          aria-label="Search documents"
          placeholder="Search by file name"
          value={searchText}
          onChange={(e) => setSearchText(e.target.value)}
          className={`${CONTROL} w-full sm:max-w-[320px]`}
        />
        <FilterSelect
          label="Category"
          allLabel="All categories"
          value={category}
          options={KB_CATEGORIES.map((c) => ({ value: c, label: c }))}
          onChange={(v) => {
            setCategory(v);
            setPage(1);
          }}
        />
        <FilterSelect
          label="Status"
          allLabel="All statuses"
          value={status}
          options={DOCUMENT_STATUSES.map((s) => ({
            value: s,
            label: STATUS_LABELS[s],
          }))}
          onChange={(v) => {
            setStatus(v);
            setPage(1);
          }}
        />
        {onUpload && (
          <Button
            type="button"
            size="lg"
            onClick={onUpload}
            data-upload-trigger=""
            className="ml-auto gap-2 px-3 hover:bg-primary-hover pointer-coarse:h-11"
          >
            <Upload
              {...ICON_PROPS}
              className="size-[18px]"
              aria-hidden="true"
            />
            Upload
          </Button>
        )}
      </div>

      {errorMessage !== null && (
        <ErrorBanner
          message={errorMessage}
          actionLabel="Try again"
          onAction={() => void query.refetch()}
        />
      )}

      {actionError !== null && (
        <ErrorBanner
          message={actionError}
          actionLabel="Dismiss"
          onAction={() => setActionError(null)}
        />
      )}

      {(data || errorMessage === null) && (
        <div className="mt-6">
          <Table
            aria-label="Documents"
            aria-busy={query.isFetching && query.isPlaceholderData}
            className="min-w-[880px]"
          >
            <TableHeader>
              <TableRow className="border-border hover:bg-transparent">
                {COLUMNS.map((c) => (
                  <TableHead
                    key={c}
                    scope="col"
                    className={
                      c === "File"
                        ? `${HEAD} sticky left-0 bg-background`
                        : HEAD
                    }
                  >
                    {c}
                  </TableHead>
                ))}
                <TableHead scope="col" className={`${HEAD} w-16 text-right`}>
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {!data ? (
                <TableRow className="hover:bg-transparent">
                  <TableCell colSpan={COLUMN_COUNT} className="p-0">
                    <p
                      role="status"
                      className="py-12 text-center text-[15px] leading-6 text-fg-muted"
                    >
                      {LOADING_MESSAGE}
                    </p>
                  </TableCell>
                </TableRow>
              ) : data.total === 0 ? (
                <TableRow className="hover:bg-transparent">
                  <TableCell colSpan={COLUMN_COUNT} className="p-0">
                    <div className="flex flex-col items-center gap-2 py-12">
                      <p className="text-base leading-6 font-semibold text-fg">
                        {filtered ? NO_MATCH_MESSAGE : EMPTY_LIST_MESSAGE}
                      </p>
                      {filtered && (
                        <button
                          type="button"
                          onClick={clearFilters}
                          className="rounded-[6px] text-sm leading-5 font-medium text-primary underline underline-offset-4 outline-none hover:text-primary-hover focus-visible:ring-3 focus-visible:ring-ring/50"
                        >
                          {CLEAR_FILTERS_LABEL}
                        </button>
                      )}
                      {!filtered && onUpload && (
                        <Button
                          type="button"
                          variant="outline"
                          size="lg"
                          onClick={onUpload}
                          className="mt-2 bg-surface px-3 text-fg hover:bg-subtle pointer-coarse:h-11"
                        >
                          Upload document
                        </Button>
                      )}
                    </div>
                  </TableCell>
                </TableRow>
              ) : (
                data.items.map((d) => (
                  <TableRow
                    key={d.id}
                    className="group border-border hover:bg-subtle"
                  >
                    <TableCell
                      className={`${CELL} sticky left-0 max-w-[320px] bg-background group-hover:bg-subtle`}
                    >
                      <span
                        title={d.filename}
                        className="block truncate font-mono"
                      >
                        {d.filename}
                      </span>
                    </TableCell>
                    <TableCell className={CELL}>{d.category ?? "—"}</TableCell>
                    <TableCell className={CELL}>
                      {d.uploaded_by_email ?? "—"}
                    </TableCell>
                    <TableCell className={CELL}>
                      {formatUploadDate(d.created_at)}
                    </TableCell>
                    <TableCell className={CELL}>
                      <div className="flex flex-col items-start gap-1">
                        <StatusBadge status={d.status} />
                        {d.status === "failed" && d.error_message && (
                          <span className="text-[12.5px] leading-[18px] whitespace-normal text-danger">
                            {d.error_message}
                          </span>
                        )}
                        <UpdatingCaption
                          version={updatingToVersion(d, data.items)}
                        />
                      </div>
                    </TableCell>
                    <TableCell className={CELL}>v{d.version}</TableCell>
                    <TableCell className={`${CELL} text-right`}>
                      <AdminDocumentRowActions
                        doc={d}
                        busy={retrying.has(d.id)}
                        onReplace={(row) => onReplace?.(row)}
                        onRetry={(row) => void onRetry(row)}
                        onDelete={onDelete}
                      />
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </div>
      )}

      <DeleteDocumentDialog
        document={deleteTarget}
        busy={deleteBusy}
        message={deleteMessage}
        onConfirm={() => void confirmDelete()}
        onCancel={cancelDelete}
        onCloseAutoFocus={returnFocusAfterDelete}
      />

      {data && data.total > ADMIN_DOCS_PAGE_SIZE && (
        <div className="mt-4 flex items-center justify-end gap-4">
          <span className="text-[12.5px] leading-[18px] text-fg-muted">
            Page {page} of {pages}
          </span>
          <Button
            type="button"
            variant="outline"
            size="lg"
            disabled={page <= 1}
            onClick={() => setPage((p) => p - 1)}
            className="px-3 pointer-coarse:h-11"
          >
            Previous
          </Button>
          <Button
            type="button"
            variant="outline"
            size="lg"
            disabled={page >= pages}
            onClick={() => setPage((p) => p + 1)}
            className="px-3 pointer-coarse:h-11"
          >
            Next
          </Button>
        </div>
      )}
    </div>
  );
}
