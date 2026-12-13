/* eslint-disable react-refresh/only-export-components -- test helper module, not a Fast Refresh boundary */
import { vi } from "vitest";
import { Route, Routes, useLocation } from "react-router";
import userEvent from "@testing-library/user-event";
import { renderWithProviders } from "@/test/render";
import { AuthContext, type AuthContextValue } from "@/auth/AuthContext";
import { AdminModeProvider } from "@/auth/AdminModeProvider";
import { createTokenStore } from "@/auth/tokenStore";
import type { ApiClient } from "@/api/client";
import { ApiError } from "@/api/errors";
import type { ChatSummary, DocumentOut } from "@/api/types";
import { AppLayout } from "@/components/layout/AppLayout";
import { DocumentsPage, KnowledgePage } from "@/pages";

const ME = {
  id: "u1",
  email: "user@example.com",
  role: "user",
  organization_id: "o1",
  organization_name: "Org",
  passkey_set: false,
  must_change_password: false,
} as const;

export function PathProbe() {
  return <div data-testid="path">{useLocation().pathname}</div>;
}

export function chatSummary(
  id: string,
  status: string | null,
  title = "New chat",
): ChatSummary {
  return {
    id,
    mode: "upload",
    title,
    document_id: status === null ? null : `d-${id}`,
    document_status: status,
    updated_at: new Date().toISOString(),
  };
}

export function documentOut(chatId: string | null): DocumentOut {
  return {
    id: "d-new",
    filename: "Policy.pdf",
    scope: "personal",
    status: "pending",
    error_message: null,
    category: null,
    effective_date: null,
    version: 1,
    page_count: null,
    uploaded_by_email: null,
    chat_id: chatId,
    created_at: new Date().toISOString(),
  };
}

export function docFor(
  id: string,
  status: DocumentOut["status"],
  over: Partial<DocumentOut> = {},
): DocumentOut {
  return {
    ...documentOut("c1"),
    id,
    status,
    filename: "Policy.pdf",
    ...over,
  };
}

export function duplicateError(
  kind: "duplicate_name" | "duplicate_identical",
  filename = "Policy.pdf",
  message = "A file with this name already exists.",
) {
  return new ApiError(409, kind, message, null, {
    kind,
    existing: { ...documentOut("c-old"), filename },
    allowed_actions:
      kind === "duplicate_name"
        ? ["replace", "keep_both", "cancel"]
        : ["cancel"],
    suggested_filename: "Policy (2).pdf",
  });
}

export type Handler = (
  path: string,
  init?: { method?: string; formData?: FormData },
) => unknown;

export function renderMyDocs(handler: Handler, route = "/documents") {
  const request = vi.fn(async (path: string, init?: never) => {
    const out = await handler(path, init);
    const detail = /^\/chats\/([^?/]+)$/.exec(path);
    // Default chat detail so a navigation to /documents/:id has something to load.
    if (detail && (out === undefined || Array.isArray(out)))
      return { ...chatSummary(detail[1], "pending"), messages: [] };
    const doc = /^\/documents\/([^?/]+)$/.exec(path);
    const method = (init as { method?: string } | undefined)?.method;
    // Default document so an opened chat has a panel to load (GET only).
    if (
      doc &&
      (method === undefined || method === "GET") &&
      (out === undefined || Array.isArray(out))
    )
      return docFor(doc[1], "pending");
    return out;
  });
  const client = { request } as unknown as ApiClient;
  const adminClient = {
    request: vi.fn(async () => undefined),
  } as unknown as ApiClient;
  const value: AuthContextValue = {
    status: "authenticated",
    user: ME,
    startSession: vi.fn(),
    logout: vi.fn(async () => undefined),
  };
  const utils = renderWithProviders(
    <AuthContext.Provider value={value}>
      <AdminModeProvider client={adminClient} store={createTokenStore()}>
        <PathProbe />
        <Routes>
          <Route element={<AppLayout client={client} />}>
            <Route
              path="/knowledge"
              element={<KnowledgePage client={client} />}
            />
            <Route
              path="/documents"
              element={<DocumentsPage client={client} />}
            />
            <Route
              path="/documents/:chatId"
              element={<DocumentsPage client={client} />}
            />
          </Route>
        </Routes>
      </AdminModeProvider>
    </AuthContext.Provider>,
    { route },
  );
  const posts = () =>
    request.mock.calls.filter(
      ([p, i]) =>
        p === "/documents" &&
        (i as { method?: string } | undefined)?.method === "POST",
    );
  const lastForm = (n = -1) =>
    (posts().at(n)?.[1] as unknown as { formData: FormData }).formData;
  const listGets = () =>
    request.mock.calls.filter(([p]) => p === "/chats?mode=upload").length;
  return {
    ...utils,
    request,
    user: userEvent.setup({ applyAccept: false }),
    posts,
    lastForm,
    listGets,
  };
}

export function fileOf(name: string, bytes = 1024, type = "application/pdf") {
  return new File([new Uint8Array(bytes)], name, { type });
}

import { screen, within } from "@testing-library/react";

export const sidebarInput = () =>
  within(screen.getByRole("navigation", { name: "Sidebar" })).getByLabelText(
    "Choose a file to upload",
  );
export const zoneInput = () =>
  within(
    screen.getByRole("region", { name: "Upload a document" }),
  ).getByLabelText("Choose a file to upload");
export const path = () => screen.getByTestId("path").textContent;
