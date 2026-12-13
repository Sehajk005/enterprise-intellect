import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router";
import { renderWithProviders } from "@/test/render";
import { AuthContext, type AuthContextValue } from "@/auth/AuthContext";
import { AdminModeProvider } from "@/auth/AdminModeProvider";
import { createTokenStore } from "@/auth/tokenStore";
import type { ApiClient } from "@/api/client";
import type { MessageOut } from "@/api/types";
import { AppLayout } from "@/components/layout/AppLayout";
import { KnowledgePage } from "@/pages/KnowledgePage";
import { DocumentsPage } from "@/pages/DocumentsPage";
import { controlledSse, type ControlledSse } from "@/test/sse";

const ME = {
  id: "u1",
  email: "user@example.com",
  role: "user",
  organization_id: "o1",
  organization_name: "Org",
  passkey_set: false,
  must_change_password: false,
} as const;

const NOT_FOUND_REPLY = "I couldn't find this in the company documents.";
const NOW = "2026-01-01T00:00:00Z";
const META = { message_id: "m2", rewritten_query: null };

function msg(p: Partial<MessageOut> & Pick<MessageOut, "id" | "role">) {
  return {
    content: "",
    status: "complete",
    citations: [],
    created_at: NOW,
    ...p,
  } as MessageOut;
}

function setup() {
  const server = { title: "New chat", messages: [] as MessageOut[] };
  let listCalls = 0;
  let detailCalls = 0;
  const sses: ControlledSse[] = [];
  const summary = (id: string, title: string) => ({
    id,
    mode: "kb",
    title,
    document_id: null,
    document_status: null,
    updated_at: new Date().toISOString(),
  });
  const request = vi.fn(async (path: string) => {
    if (path === "/chats?mode=kb") {
      listCalls += 1;
      return [summary("c3", server.title), summary("c1", "Leave policy")];
    }
    if (path === "/chats/c3") {
      detailCalls += 1;
      return {
        ...summary("c3", server.title),
        messages: [...server.messages],
      };
    }
    throw new Error(`unexpected ${path}`);
  });
  const stream = vi.fn(async () => {
    const s = controlledSse();
    sses.push(s);
    return s.response;
  });
  const client = { request, stream } as unknown as ApiClient;
  const adminClient = {
    request: vi.fn(async () => undefined),
  } as unknown as ApiClient;
  const value: AuthContextValue = {
    status: "authenticated",
    user: ME,
    startSession: vi.fn(),
    logout: vi.fn(async () => undefined),
  };
  renderWithProviders(
    <AuthContext.Provider value={value}>
      <AdminModeProvider client={adminClient} store={createTokenStore()}>
        <Routes>
          <Route element={<AppLayout client={client} />}>
            <Route
              path="/knowledge/:chatId"
              element={<KnowledgePage client={client} />}
            />
          </Route>
        </Routes>
      </AdminModeProvider>
    </AuthContext.Provider>,
    { route: "/knowledge/c3" },
  );

  let n = 0;
  /** What the server does for a stored answer (3.2.8), then the done frame. */
  const answer = async (
    sse: ControlledSse,
    question: string,
    title?: string,
    status: "complete" | "not_found" = "complete",
    content = "Fifteen days.",
  ) => {
    n += 1;
    const assistant = msg({
      id: `a${n}`,
      role: "assistant",
      content,
      status,
    });
    server.messages.push(
      msg({ id: `u${n}`, role: "user", content: question }),
      assistant,
    );
    if (title !== undefined) server.title = title;
    await act(async () => sse.push("done", { message: assistant }));
  };
  const failTurn = (question: string, partial: string) => {
    n += 1;
    server.messages.push(
      msg({ id: `u${n}`, role: "user", content: question }),
      msg({
        id: `a${n}`,
        role: "assistant",
        content: partial,
        status: "error",
      }),
    );
  };
  return {
    client,
    sses,
    server,
    answer,
    failTurn,
    listGets: () => listCalls,
    detailGets: () => detailCalls,
  };
}

const sidebar = () =>
  screen.getByRole("region", { name: "Company Knowledge chats" });
const row = (name: string) => within(sidebar()).findByRole("link", { name });
const noRow = (name: string) =>
  expect(within(sidebar()).queryByRole("link", { name })).toBeNull();
const box = () => screen.getByRole("textbox", { name: "Message" });
const push = (sse: ControlledSse, ev: string, data: unknown) =>
  act(async () => sse.push(ev, data));

async function ready(t: ReturnType<typeof setup>) {
  await row("New chat");
  await waitFor(() => expect(box()).toBeEnabled());
  return t.listGets();
}

async function ask(
  text: string,
  expectedSses: number,
  t: ReturnType<typeof setup>,
) {
  const user = userEvent.setup();
  await waitFor(() => expect(box()).toBeEnabled());
  await user.click(box());
  await user.keyboard(`${text}{Enter}`);
  await waitFor(() => expect(t.sses).toHaveLength(expectedSses));
  return user;
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
});
afterEach(() => vi.unstubAllGlobals());

describe("auto-title in the sidebar (3.4.5)", () => {
  it("1 AC-3.4-05 first answer: sidebar shows the trimmed first question", async () => {
    const t = setup();
    const before = await ready(t);
    const user = userEvent.setup();
    await user.click(box());
    await user.keyboard("  What is the leave policy?");
    await user.keyboard("{Shift>}{Enter}{/Shift}  {Enter}");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    await push(t.sses[0], "meta", META);
    await push(t.sses[0], "token", { text: "Fifteen days." });
    expect(await screen.findByText("Fifteen days.")).toBeInTheDocument();
    expect(await row("New chat")).toBeInTheDocument();
    expect(t.listGets()).toBe(before);

    await t.answer(
      t.sses[0],
      "What is the leave policy?",
      "What is the leave policy?",
    );
    expect(await row("What is the leave policy?")).toBeInTheDocument();
    noRow("New chat");
    expect(t.listGets()).toBe(before + 1);
    expect(
      await screen.findByRole("heading", {
        level: 1,
        name: "What is the leave policy?",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Loading chats…")).toBeNull();
    await waitFor(() => expect(box()).toBeEnabled());
  });

  it("2 AC-3.4-05 long first question shows the server's ~60-character title", async () => {
    const t = setup();
    await ready(t);
    const question =
      "Can I carry over unused annual leave into next year if my manager approves it in writing first?";
    const serverTitle =
      "Can I carry over unused annual leave into next year if my…";
    expect(serverTitle.length).toBeLessThanOrEqual(60);
    await ask(question, 1, t);
    await push(t.sses[0], "meta", META);
    await t.answer(t.sses[0], question, serverTitle);
    expect(await row(serverTitle)).toBeInTheDocument();
    noRow(question);
    noRow("New chat");
  });

  it("3 FR-3.4-06 only the first done refreshes the list", async () => {
    const t = setup();
    const before = await ready(t);
    await ask("Q one", 1, t);
    await push(t.sses[0], "meta", META);
    await t.answer(t.sses[0], "Q one", "Q one");
    expect(await row("Q one")).toBeInTheDocument();
    const after1 = t.listGets();
    const d1 = t.detailGets();
    expect(after1).toBe(before + 1);

    await ask("Q two", 2, t);
    await push(t.sses[1], "meta", META);
    await t.answer(t.sses[1], "Q two");
    await waitFor(() => expect(t.detailGets()).toBeGreaterThan(d1));
    expect(t.listGets()).toBe(after1);
    expect(await row("Q one")).toBeInTheDocument();
  });

  it("4 FR-3.4-06 a not-found first answer also refreshes the title", async () => {
    const t = setup();
    const before = await ready(t);
    await ask("Mars swallow speed?", 1, t);
    await t.answer(
      t.sses[0],
      "Mars swallow speed?",
      "Mars swallow speed?",
      "not_found",
      NOT_FOUND_REPLY,
    );
    expect(await screen.findByText(NOT_FOUND_REPLY)).toBeInTheDocument();
    expect(await row("Mars swallow speed?")).toBeInTheDocument();
    expect(t.listGets()).toBe(before + 1);
  });

  it("5 FR-3.4-06 an error does not refresh; Retry's done does", async () => {
    const t = setup();
    const before = await ready(t);
    const user = await ask("VPN setup?", 1, t);
    t.failTurn("VPN setup?", "Par");
    await push(t.sses[0], "meta", META);
    await push(t.sses[0], "token", { text: "Par" });
    await push(t.sses[0], "error", {
      code: "generation_failed",
      message: "x",
    });
    const retry = await screen.findByRole("button", { name: "Retry" });
    await waitFor(() => expect(box()).toBeEnabled());
    expect(await row("New chat")).toBeInTheDocument();
    expect(t.listGets()).toBe(before);

    await user.click(retry);
    await waitFor(() => expect(t.sses).toHaveLength(2));
    await push(t.sses[1], "meta", META);
    await t.answer(t.sses[1], "VPN setup?", "VPN setup?");
    expect(await row("VPN setup?")).toBeInTheDocument();
    expect(t.listGets()).toBe(before + 1);
    expect(screen.getAllByText("Par").length).toBeGreaterThan(0);
  });

  it("6 FR-3.4-06 a cut stream does not refresh; the next answer does", async () => {
    const t = setup();
    const before = await ready(t);
    const user = await ask("Expense limits?", 1, t);
    t.failTurn("Expense limits?", "Up to");
    await push(t.sses[0], "meta", META);
    await push(t.sses[0], "token", { text: "Up to" });
    await act(async () => t.sses[0].close());
    expect(await screen.findByText("Answer interrupted")).toBeInTheDocument();
    const retry = screen.getByRole("button", { name: "Retry" });
    expect(await row("New chat")).toBeInTheDocument();
    expect(t.listGets()).toBe(before);

    await waitFor(() => expect(box()).toBeEnabled());
    await user.click(retry);
    await waitFor(() => expect(t.sses).toHaveLength(2));
    await push(t.sses[1], "meta", META);
    await t.answer(t.sses[1], "Expense limits?", "Expense limits?");
    expect(await row("Expense limits?")).toBeInTheDocument();
    expect(t.listGets()).toBe(before + 1);
  });

  it("7 NFR-3.4-01 a title with HTML renders as text in the sidebar", async () => {
    const t = setup();
    await ready(t);
    const html = "<img src=x onerror=alert(1)> <script>alert(2)</script>";
    const user = userEvent.setup();
    await waitFor(() => expect(box()).toBeEnabled());
    await user.click(box());
    await user.paste(html);
    await user.keyboard("{Enter}");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    await push(t.sses[0], "meta", META);
    await t.answer(t.sses[0], html, html);
    expect(await row(html)).toBeInTheDocument();
    expect(sidebar().querySelector("img")).toBeNull();
    expect(sidebar().querySelector("script")).toBeNull();
  });
});

describe("auto-title for document chats (4.4.1)", () => {
  it("30 first answer in an upload chat refreshes the My Documents list", async () => {
    const stub = (id: string, title: string) => ({
      id,
      mode: "upload",
      title,
      document_id: "d1",
      document_status: "ready",
      updated_at: new Date().toISOString(),
    });
    let uploadLists = 0;
    let kbLists = 0;
    let sse: ControlledSse | null = null;
    const request = vi.fn(async (path: string) => {
      if (path === "/chats?mode=upload") {
        uploadLists += 1;
        return [stub("u1", "New chat")];
      }
      if (path === "/chats?mode=kb") {
        kbLists += 1;
        return [];
      }
      if (path === "/chats/u1")
        return { ...stub("u1", "New chat"), messages: [] };
      throw new Error(`unexpected ${path}`);
    });
    const stream = vi.fn(async () => {
      sse = controlledSse();
      return sse.response;
    });
    const client = { request, stream } as unknown as ApiClient;
    const adminClient = {
      request: vi.fn(async () => undefined),
    } as unknown as ApiClient;
    const value: AuthContextValue = {
      status: "authenticated",
      user: ME,
      startSession: vi.fn(),
      logout: vi.fn(async () => undefined),
    };
    renderWithProviders(
      <AuthContext.Provider value={value}>
        <AdminModeProvider client={adminClient} store={createTokenStore()}>
          <Routes>
            <Route element={<AppLayout client={client} />}>
              <Route
                path="/documents/:chatId"
                element={<DocumentsPage client={client} />}
              />
            </Route>
          </Routes>
        </AdminModeProvider>
      </AuthContext.Provider>,
      { route: "/documents/u1" },
    );
    await waitFor(() => expect(box()).toBeEnabled());
    const before = uploadLists;
    const user = userEvent.setup();
    await user.click(box());
    await user.keyboard("What is covered?{Enter}");
    await waitFor(() => expect(sse).not.toBeNull());
    const s = sse as unknown as ControlledSse;
    await push(s, "meta", META);
    await push(s, "done", {
      message: msg({ id: "a1", role: "assistant", content: "Leave." }),
    });
    await waitFor(() => expect(uploadLists).toBe(before + 1));
    expect(kbLists).toBe(0);
  });
});
