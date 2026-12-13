import { describe, expect, it, vi } from "vitest";
import { Link, Route, Routes } from "react-router";
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ApiClient } from "@/api/client";
import { ApiError } from "@/api/errors";
import type { ChatDetail, MessageOut } from "@/api/types";
import { EXAMPLE_QUESTIONS } from "@/lib/emptyChat";
import { KnowledgePage } from "@/pages/KnowledgePage";
import { renderWithProviders } from "@/test/render";
import { controlledSse, type ControlledSse } from "@/test/sse";
import { ChatWindow } from "./ChatWindow";

const NOT_MINE = "This chat doesn't exist or you don't have access.";
const UNAVAILABLE =
  "The assistant is temporarily unavailable, please try again.";

function msg(p: Partial<MessageOut> & Pick<MessageOut, "id" | "role">) {
  return {
    content: "",
    status: "complete",
    citations: [],
    created_at: "2026-01-01T00:00:00Z",
    ...p,
  } as MessageOut;
}
function detail(
  id: string,
  messages: MessageOut[],
  title = "Leave",
): ChatDetail {
  return {
    id,
    mode: "kb",
    title,
    document_id: null,
    document_status: null,
    updated_at: "2026-01-01T00:00:00Z",
    messages,
  };
}

/** Fake client: `server` is the mutable list GET /chats/c1 returns. */
function setup(
  opts: {
    server?: MessageOut[];
    get?: () => Promise<ChatDetail>;
    streams?: ControlledSse[];
    streamImpl?: () => Promise<Response>;
  } = {},
) {
  const server = opts.server ?? [];
  const sses: ControlledSse[] = [];
  const request = vi.fn(async (path: string) => {
    if (opts.get) return opts.get();
    const id = path.split("/")[2] ?? "c1";
    return detail(id, [...server]);
  });
  const signals: (AbortSignal | undefined)[] = [];
  const stream = vi.fn(
    async (_path: string, init?: { signal?: AbortSignal }) => {
      signals.push(init?.signal);
      if (opts.streamImpl) return opts.streamImpl();
      const s = controlledSse();
      sses.push(s);
      return s.response;
    },
  );
  const client = { request, stream } as unknown as ApiClient;
  return { client, request, stream, server, sses, signals };
}
const box = () => screen.getByRole("textbox", { name: "Message" });
const send = () => screen.getByRole("button", { name: "Send message" });
const log = () => screen.getByRole("log", { name: "Messages" });
const META = { message_id: "m2", rewritten_query: null };

async function ask(text: string) {
  const user = userEvent.setup();
  await waitFor(() => expect(box()).toBeEnabled());
  await user.click(box());
  await user.keyboard(`${text}{Enter}`);
  return user;
}
const flush = (fn: () => void) => act(async () => fn());

describe("ChatWindow", () => {
  it("FR-3.4-02 loads the chat: skeleton, then history in order", async () => {
    let resolve!: (d: ChatDetail) => void;
    const t = setup({
      get: () => new Promise<ChatDetail>((r) => (resolve = r)),
    });
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    expect(screen.getByRole("status")).toHaveTextContent("Loading chat…");
    expect(box()).toBeDisabled();
    await act(async () =>
      resolve(
        detail("c1", [
          msg({ id: "1", role: "user", content: "Q1" }),
          msg({ id: "2", role: "assistant", content: "A1" }),
          msg({
            id: "3",
            role: "assistant",
            content: "Partial",
            status: "error",
          }),
        ]),
      ),
    );
    expect(
      await screen.findByRole("heading", { level: 1, name: "Leave" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Company Knowledge")).toBeInTheDocument();
    const text = log().textContent ?? "";
    expect(text.indexOf("Q1")).toBeLessThan(text.indexOf("A1"));
    expect(text.indexOf("A1")).toBeLessThan(text.indexOf("Partial"));
    expect(text.indexOf("Partial")).toBeLessThan(
      text.indexOf("Answer interrupted"),
    );
    expect(box()).toBeEnabled();
  });

  it("AC-3.4-02 tokens append in order; input locks while streaming and unlocks on done", async () => {
    const q = "What is the leave policy?";
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask(q);
    expect(within(log()).getByText(q)).toBeInTheDocument();
    expect(box()).toBeDisabled();
    expect(send()).toBeDisabled();
    expect(log()).toHaveAttribute("aria-busy", "true");
    expect(screen.queryByText("Thinking…")).toBeNull();
    await waitFor(() => expect(t.sses).toHaveLength(1));
    const sse = t.sses[0];
    await flush(() => sse.push("meta", META));
    expect(await screen.findByText("Thinking…")).toBeInTheDocument();
    await flush(() => sse.push("token", { text: "Hel" }));
    expect(await screen.findByText("Hel")).toBeInTheDocument();
    await flush(() => sse.push("token", { text: "lo " }));
    expect(await screen.findByText("Hello")).toBeInTheDocument();
    await flush(() => sse.push("token", { text: "world" }));
    expect(await screen.findByText("Hello world")).toBeInTheDocument();
    expect(log().querySelector("[data-caret]")).not.toBeNull();
    expect(box()).toBeDisabled();
    const done = msg({
      id: "m2",
      role: "assistant",
      content: "Hello world",
    });
    t.server.push(msg({ id: "u1", role: "user", content: q }), done);
    await flush(() => sse.push("done", { message: done }));
    await waitFor(() => expect(box()).toBeEnabled());
    expect(send()).toBeDisabled(); // empty draft
    expect(screen.queryByText("Thinking…")).toBeNull();
    expect(log().querySelector("[data-caret]")).toBeNull();
    expect(screen.getAllByText("Hello world")).toHaveLength(1);
    expect(screen.getAllByText(q)).toHaveLength(1);
    expect(log()).not.toHaveAttribute("aria-busy");
    await waitFor(() => expect(box()).toHaveFocus());
    expect(box()).toHaveValue("");
  });

  it("FR-3.4-03 input unlocks on an error event; the partial answer is kept", async () => {
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    const sse = t.sses[0];
    t.server.push(
      msg({ id: "u1", role: "user", content: "Q" }),
      msg({ id: "m2", role: "assistant", content: "Part", status: "error" }),
    );
    await flush(() => {
      sse.push("meta", META);
      sse.push("token", { text: "Part" });
      sse.push("error", { code: "upstream_unavailable", message: "x" });
    });
    await waitFor(() => expect(box()).toBeEnabled());
    expect(screen.getAllByText("Part")).toHaveLength(1);
    expect(screen.getByText("Answer interrupted")).toBeInTheDocument();
  });

  it("error event before any token shows the unavailable wording", async () => {
    for (const withMeta of [true, false]) {
      const t = setup();
      const { unmount } = renderWithProviders(
        <ChatWindow chatId="c1" client={t.client} />,
        {
          route: "/knowledge/c1",
        },
      );
      await ask("Q");
      await waitFor(() => expect(t.sses).toHaveLength(1));
      t.server.push(
        msg({ id: "u1", role: "user", content: "Q" }),
        msg({ id: "m2", role: "assistant", content: "", status: "error" }),
      );
      await flush(() => {
        if (withMeta) t.sses[0].push("meta", META);
        t.sses[0].push("error", { code: "upstream_unavailable", message: "x" });
      });
      expect(await screen.findByText(UNAVAILABLE)).toBeInTheDocument();
      await waitFor(() => expect(box()).toBeEnabled());
      unmount();
    }
  });

  it("stream cut keeps the partial with Answer interrupted", async () => {
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    await flush(() => {
      t.sses[0].push("meta", META);
      t.sses[0].push("token", { text: "Half" });
    });
    await screen.findByText("Half");
    await flush(() => t.sses[0].close());
    expect(await screen.findByText("Answer interrupted")).toBeInTheDocument();
    expect(screen.getByText("Half")).toBeInTheDocument();
    await waitFor(() => expect(box()).toBeEnabled());
  });

  it("not-found turn (done only) renders the fixed reply", async () => {
    const reply = "I couldn't find this in the company documents.";
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    expect(screen.queryByText("Thinking…")).toBeNull();
    const done = msg({
      id: "m2",
      role: "assistant",
      content: reply,
      status: "not_found",
    });
    t.server.push(msg({ id: "u1", role: "user", content: "Q" }), done);
    await flush(() => t.sses[0].push("done", { message: done }));
    expect(await screen.findByText(reply)).toBeInTheDocument();
    await waitFor(() => expect(box()).toBeEnabled());
  });

  it("pre-stream 404 restores the question and shows the server message", async () => {
    const t = setup({
      streamImpl: () =>
        Promise.reject(new ApiError(404, "not_found", NOT_MINE)),
    });
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("My question");
    expect(await screen.findByRole("alert")).toHaveTextContent(NOT_MINE);
    expect(screen.queryByRole("log")).toBeNull();
    expect(
      screen.getByRole("list", { name: "Example questions" }),
    ).toBeInTheDocument();
    expect(box()).toHaveValue("My question");
    expect(box()).toBeEnabled();
  });

  it("FS-3.3 edge: a second send while streaming is blocked", async () => {
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    const user = await ask("Q");
    await user.keyboard("{Enter}{Enter}");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    await flush(() => t.sses[0].push("meta", META));
    await user.keyboard("{Enter}");
    expect(t.stream).toHaveBeenCalledTimes(1);
  });

  it("done writes the turn into the chat cache and refetches", async () => {
    const t = setup();
    const { queryClient } = renderWithProviders(
      <ChatWindow chatId="c1" client={t.client} />,
      {
        route: "/knowledge/c1",
      },
    );
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    const done = msg({ id: "m2", role: "assistant", content: "A" });
    t.server.push(msg({ id: "u1", role: "user", content: "Q" }), done);
    await flush(() => {
      t.sses[0].push("meta", META);
      t.sses[0].push("token", { text: "A" });
      t.sses[0].push("done", { message: done });
    });
    await waitFor(() => expect(t.request).toHaveBeenCalledTimes(2));
    const cached = queryClient.getQueryData<ChatDetail>(["chat", "c1"]);
    expect(cached?.messages.at(-2)?.content).toBe("Q");
    expect(cached?.messages.at(-1)?.id).toBe("m2");
  });

  it("unmount mid-stream aborts the request", async () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    const t = setup();
    const { unmount } = renderWithProviders(
      <ChatWindow chatId="c1" client={t.client} />,
      {
        route: "/knowledge/c1",
      },
    );
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    await flush(() => t.sses[0].push("meta", META));
    unmount();
    expect(t.signals[0]?.aborted).toBe(true);
    await act(async () => {});
    expect(spy).not.toHaveBeenCalled();
    spy.mockRestore();
  });

  it("edge: direct link to a chat that isn't yours shows the not-found screen", async () => {
    for (const err of [
      new ApiError(404, "not_found", NOT_MINE),
      new ApiError(422, "validation_error", "Invalid."),
    ]) {
      const t = setup({ get: () => Promise.reject(err) });
      const { unmount } = renderWithProviders(
        <ChatWindow chatId="c1" client={t.client} />,
        {
          route: "/knowledge/c1",
        },
      );
      expect(await screen.findByText(NOT_MINE)).toBeInTheDocument();
      expect(
        screen.getByRole("link", { name: "Back to chats" }),
      ).toHaveAttribute("href", "/knowledge");
      expect(screen.queryByRole("textbox", { name: "Message" })).toBeNull();
      unmount();
    }
  });

  it("a failed chat load offers Try again", async () => {
    const msgText = "Something went wrong on our side. Please try again.";
    const get = vi
      .fn()
      .mockRejectedValueOnce(new ApiError(500, "internal_error", msgText))
      .mockResolvedValue(
        detail("c1", [msg({ id: "1", role: "user", content: "Q1" })]),
      );
    const t = setup({ get });
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(msgText);
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Q1")).toBeInTheDocument();
    expect(get).toHaveBeenCalledTimes(2);
  });

  it("NFR-3.4-01 HTML in streamed tokens renders as text", async () => {
    const a = "<script>alert(1)</script>";
    const b = "<img src=x onerror=alert(1)>";
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    const done = msg({ id: "m2", role: "assistant", content: a + b });
    t.server.push(msg({ id: "u1", role: "user", content: "Q" }), done);
    await flush(() => {
      t.sses[0].push("meta", META);
      t.sses[0].push("token", { text: a });
      t.sses[0].push("token", { text: b });
    });
    await waitFor(() => expect(log().textContent).toContain(a + b));
    await flush(() => t.sses[0].push("done", { message: done }));
    await waitFor(() => expect(box()).toBeEnabled());
    expect(log().textContent).toContain(a + b);
    expect(log().querySelector("script, img")).toBeNull();
  });

  it("NFR-3.4-03 1,000 tokens render complete and in order", async () => {
    const tokens = Array.from({ length: 1000 }, (_, i) => `t${i} `);
    const full = tokens.join("");
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    const done = msg({ id: "m2", role: "assistant", content: full });
    t.server.push(msg({ id: "u1", role: "user", content: "Q" }), done);
    await flush(() => {
      t.sses[0].push("meta", META);
      for (const tk of tokens) t.sses[0].push("token", { text: tk });
    });
    await waitFor(() =>
      expect(log().textContent?.replace(/\s+/g, " ")).toContain(
        full.replace(/\s+/g, " ").trim(),
      ),
    );
    await flush(() => t.sses[0].push("done", { message: done }));
    await waitFor(() => expect(box()).toBeEnabled());
    expect((log().textContent ?? "").split("t999").length - 1).toBe(1);
    expect(log().textContent).toBe("Q" + full.trimEnd());
  });

  it("AC-3.4-03 end to end: streamed answer becomes markdown with chips on done, HTML stays text", async () => {
    const alert = vi.spyOn(window, "alert").mockImplementation(() => {});
    const PDF = {
      document_id: "d1",
      filename: "HR_Leave_Policy_v2.pdf",
      page: 4,
      section: "Annual leave",
      chunk_index: 3,
      score: 0.82,
    };
    const TXT = {
      document_id: "d2",
      filename: "Remote_Work_Guidelines.txt",
      page: null,
      section: "Eligibility",
      chunk_index: 0,
      score: 0.77,
    };
    const a = "**Annual** leave is 22 days. ";
    const b = "<img src=x onerror=alert(1)>";
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    const user = await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    await flush(() => {
      t.sses[0].push("meta", META);
      t.sses[0].push("token", { text: a });
      t.sses[0].push("token", { text: b });
    });
    await waitFor(() => expect(log().textContent).toContain("**Annual**"));
    expect(log().querySelector("strong")).toBeNull();
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
    const done = msg({
      id: "m2",
      role: "assistant",
      content: a + b,
      citations: [PDF, TXT],
    });
    t.server.push(msg({ id: "u1", role: "user", content: "Q" }), done);
    await flush(() => t.sses[0].push("done", { message: done }));
    await waitFor(() => expect(box()).toBeEnabled());
    expect(log().querySelector("strong")?.textContent).toBe("Annual");
    expect(log().textContent).toContain(b);
    expect(log().querySelector("img, script, [onerror]")).toBeNull();
    const pdfChip = screen.getByRole("button", {
      name: "HR_Leave_Policy_v2.pdf · p. 4 · Annual leave",
    });
    expect(
      screen.getByRole("button", {
        name: "Remote_Work_Guidelines.txt · Eligibility",
      }),
    ).toBeInTheDocument();
    await user.click(pdfChip);
    const dialog = await screen.findByRole("dialog", {
      name: "Source details",
    });
    expect(within(dialog).getByText("Page").nextSibling?.textContent).toBe("4");
    expect(alert).not.toHaveBeenCalled();
    alert.mockRestore();
  });

  it("history after reload shows chips for stored answers", async () => {
    const TXT = {
      document_id: "d2",
      filename: "Remote_Work_Guidelines.txt",
      page: null,
      section: "Eligibility",
      chunk_index: 0,
      score: 0.77,
    };
    const t = setup({
      server: [
        msg({ id: "u1", role: "user", content: "Q" }),
        msg({ id: "a1", role: "assistant", content: "A", citations: [TXT] }),
      ],
    });
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    const chip = await screen.findByRole("button", {
      name: "Remote_Work_Guidelines.txt · Eligibility",
    });
    expect(chip).toBeInTheDocument();
    expect(screen.getAllByRole("list", { name: "Sources" })).toHaveLength(1);
    expect(within(log()).getAllByRole("button")).toHaveLength(1);
  });

  it("switching chats aborts the old stream and resets the composer", async () => {
    const t = setup();
    renderWithProviders(
      <>
        <Link to="/knowledge/c2">go</Link>
        <Routes>
          <Route
            path="/knowledge/:chatId"
            element={<KnowledgePage client={t.client} />}
          />
        </Routes>
      </>,
      { route: "/knowledge/c1" },
    );
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    await flush(() => t.sses[0].push("meta", META));
    await userEvent.setup().click(screen.getByRole("link", { name: "go" }));
    await waitFor(() => expect(t.signals[0]?.aborted).toBe(true));
    await waitFor(() => expect(box()).toBeEnabled());
    expect(box()).toHaveValue("");
    expect(screen.queryByRole("log")).toBeNull();
    expect(screen.queryByText("Q")).toBeNull();
    expect(t.request).toHaveBeenCalledWith("/chats/c2", expect.anything());
  });

  it("AC-3.4-04 a chat with no messages shows the empty-chat screen", async () => {
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    expect(
      await screen.findByRole("heading", { level: 1, name: "Leave" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", {
        level: 2,
        name: /^Good (morning|afternoon|evening)$/,
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Ask anything about company policies."),
    ).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Example questions" });
    expect(within(list).getAllByRole("button")).toHaveLength(3);
    await waitFor(() => expect(box()).toBeEnabled());
    expect(screen.queryByRole("log")).toBeNull();
  });

  it("FR-3.4-05 clicking an example sends it as a turn", async () => {
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    const user = userEvent.setup();
    await user.click(
      await screen.findByRole("button", { name: EXAMPLE_QUESTIONS[0] }),
    );
    await waitFor(() => expect(t.sses).toHaveLength(1));
    expect(t.stream).toHaveBeenCalledTimes(1);
    expect(t.stream).toHaveBeenCalledWith(
      "/chats/c1/messages",
      expect.objectContaining({ json: { content: EXAMPLE_QUESTIONS[0] } }),
    );
    expect(within(log()).getByText(EXAMPLE_QUESTIONS[0])).toBeInTheDocument();
    expect(
      screen.queryByRole("list", { name: "Example questions" }),
    ).toBeNull();
    expect(box()).toBeDisabled();
    expect(box()).toHaveValue("");
    const done = msg({
      id: "m2",
      role: "assistant",
      content: "Fourteen days.",
    });
    t.server.push(
      msg({ id: "u1", role: "user", content: EXAMPLE_QUESTIONS[0] }),
      done,
    );
    await flush(() => {
      t.sses[0].push("meta", META);
      t.sses[0].push("token", { text: "Fourteen days." });
      t.sses[0].push("done", { message: done });
    });
    await waitFor(() => expect(box()).toBeEnabled());
    await waitFor(() => expect(box()).toHaveFocus());
    expect(screen.getByText("Fourteen days.")).toBeInTheDocument();
  });

  it("example rejected before the stream returns to the empty screen with the question in the composer", async () => {
    const t = setup({
      streamImpl: () =>
        Promise.reject(new ApiError(503, "upstream_unavailable", UNAVAILABLE)),
    });
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: EXAMPLE_QUESTIONS[1] }));
    expect(await screen.findByRole("alert")).toHaveTextContent(UNAVAILABLE);
    expect(
      await screen.findByRole("list", { name: "Example questions" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("log")).toBeNull();
    await waitFor(() => expect(box()).toHaveValue(EXAMPLE_QUESTIONS[1]));
    expect(box()).toBeEnabled();
  });

  it.each([
    [
      "AC-3.4-04 mocked not_found done renders the muted bubble, no chips, no Retry",
      "I couldn't find this in the company documents.",
    ],
    [
      "AC-3.4-04 mocked KB-empty done renders the KB-empty message",
      "The company knowledge base is empty. Ask your admin to add documents.",
    ],
  ])("%s", async (_n, reply) => {
    const PDF = {
      document_id: "d1",
      filename: "HR_Leave_Policy_v2.pdf",
      page: 4,
      section: "Annual leave",
      chunk_index: 3,
      score: 0.82,
    };
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    const done = msg({
      id: "m2",
      role: "assistant",
      content: reply,
      status: "not_found",
      citations: [PDF],
    });
    t.server.push(msg({ id: "u1", role: "user", content: "Q" }), done);
    await flush(() => t.sses[0].push("done", { message: done }));
    await waitFor(() => expect(box()).toBeEnabled());
    const el = log().querySelector('[data-state="not-found"]') as HTMLElement;
    expect(el.textContent?.trim()).toBe(reply);
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("AC-3.4-04 edge Retry after an error event re-sends the same question; the failed message stays", async () => {
    const q = "What is the leave policy?";
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask(q);
    await waitFor(() => expect(t.sses).toHaveLength(1));
    t.server.push(
      msg({ id: "u1", role: "user", content: q }),
      msg({ id: "m2", role: "assistant", content: "", status: "error" }),
    );
    await flush(() => {
      t.sses[0].push("meta", META);
      t.sses[0].push("error", { code: "upstream_unavailable", message: "x" });
    });
    expect(await screen.findByText(UNAVAILABLE)).toBeInTheDocument();
    await waitFor(() => expect(box()).toBeEnabled());
    const retry = screen.getByRole("button", { name: "Retry" });
    expect(retry).toBeEnabled();
    const user = userEvent.setup();
    await user.click(retry);
    await waitFor(() => expect(t.sses).toHaveLength(2));
    expect(t.stream).toHaveBeenCalledTimes(2);
    expect(t.stream).toHaveBeenLastCalledWith(
      "/chats/c1/messages",
      expect.objectContaining({ json: { content: q } }),
    );
    expect(screen.getByRole("button", { name: "Retry" })).toBeDisabled();
    expect(within(log()).getAllByText(q)).toHaveLength(2);
    const done = msg({ id: "m4", role: "assistant", content: "22 days." });
    t.server.push(msg({ id: "u3", role: "user", content: q }), done);
    await flush(() => {
      t.sses[1].push("meta", META);
      t.sses[1].push("token", { text: "22 days." });
      t.sses[1].push("done", { message: done });
    });
    await waitFor(() => expect(box()).toBeEnabled());
    const text = log().textContent ?? "";
    const first = text.indexOf(q);
    const un = text.indexOf(UNAVAILABLE);
    const second = text.indexOf(q, un);
    const ans = text.indexOf("22 days.");
    expect(first).toBeLessThan(un);
    expect(un).toBeLessThan(second);
    expect(second).toBeLessThan(ans);
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  });

  it("AC-3.4-04 stream cut shows Answer interrupted with Retry that re-sends", async () => {
    const t = setup();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("Q");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    t.server.push(
      msg({ id: "u1", role: "user", content: "Q" }),
      msg({ id: "m2", role: "assistant", content: "Half", status: "error" }),
    );
    await flush(() => {
      t.sses[0].push("meta", META);
      t.sses[0].push("token", { text: "Half" });
    });
    await screen.findByText("Half");
    await flush(() => t.sses[0].close());
    expect(await screen.findByText("Answer interrupted")).toBeInTheDocument();
    await waitFor(() => expect(box()).toBeEnabled());
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(t.stream).toHaveBeenCalledTimes(2));
    expect(t.stream).toHaveBeenLastCalledWith(
      "/chats/c1/messages",
      expect.objectContaining({ json: { content: "Q" } }),
    );
    expect(within(log()).getByText("Half")).toBeInTheDocument();
  });

  it("Retry is disabled while another turn streams", async () => {
    const t = setup({
      server: [
        msg({ id: "u1", role: "user", content: "Q1" }),
        msg({ id: "a1", role: "assistant", content: "", status: "error" }),
      ],
    });
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await ask("Q2");
    await waitFor(() => expect(t.sses).toHaveLength(1));
    const retry = screen.getByRole("button", { name: "Retry" });
    expect(retry).toBeDisabled();
    await userEvent.setup().click(retry);
    expect(t.stream).toHaveBeenCalledTimes(1);
    const done = msg({ id: "m3", role: "assistant", content: "A2" });
    t.server.push(msg({ id: "u2", role: "user", content: "Q2" }), done);
    await flush(() => {
      t.sses[0].push("meta", META);
      t.sses[0].push("done", { message: done });
    });
    await waitFor(() => expect(box()).toBeEnabled());
    expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled();
  });

  it("stored error from history offers Retry for its own question", async () => {
    const t = setup({
      server: [
        msg({ id: "u1", role: "user", content: "Q1" }),
        msg({ id: "a1", role: "assistant", content: "A1" }),
        msg({ id: "u2", role: "user", content: "Q2" }),
        msg({ id: "a2", role: "assistant", content: "", status: "error" }),
      ],
    });
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: "Retry" }));
    await waitFor(() => expect(t.stream).toHaveBeenCalledTimes(1));
    expect(t.stream).toHaveBeenCalledWith(
      "/chats/c1/messages",
      expect.objectContaining({ json: { content: "Q2" } }),
    );
  });

  it("Retry rejected before the stream shows the alert and keeps the failed message", async () => {
    const t = setup({
      server: [
        msg({ id: "u1", role: "user", content: "Q1" }),
        msg({ id: "a1", role: "assistant", content: "", status: "error" }),
      ],
      streamImpl: () =>
        Promise.reject(
          new ApiError(
            429,
            "rate_limited",
            "Too many requests. Please wait a moment.",
          ),
        ),
    });
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />, {
      route: "/knowledge/c1",
    });
    await userEvent
      .setup()
      .click(await screen.findByRole("button", { name: "Retry" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Too many requests. Please wait a moment.",
    );
    expect(screen.getByText(UNAVAILABLE)).toBeInTheDocument();
    expect(box()).toHaveValue("");
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Retry" })).toBeEnabled(),
    );
  });

  it("UI/UX §9 error-state buttons are 44 px on touch", async () => {
    const t = setup({
      get: () => Promise.reject(new ApiError(404, "not_found", NOT_MINE)),
    });
    const { unmount } = renderWithProviders(
      <ChatWindow chatId="c1" client={t.client} />,
      {
        route: "/knowledge/c1",
      },
    );
    expect(
      (await screen.findByRole("link", { name: "Back to chats" })).className,
    ).toContain("pointer-coarse:h-11");
    unmount();
    const t2 = setup({
      get: () =>
        Promise.reject(
          new ApiError(500, "internal_error", "Something went wrong."),
        ),
    });
    renderWithProviders(<ChatWindow chatId="c1" client={t2.client} />, {
      route: "/knowledge/c1",
    });
    expect(
      (await screen.findByRole("button", { name: "Try again" })).className,
    ).toContain("pointer-coarse:h-11");
  });

  it("22 composerLock disables the composer and shows its text; Knowledge unchanged", async () => {
    const t = setup();
    const locked = renderWithProviders(
      <ChatWindow
        chatId="c1"
        client={t.client}
        mode="upload"
        composerLock="Preparing your document…"
      />,
    );
    await screen.findByRole("heading", { name: "Leave" });
    expect(box()).toBeDisabled();
    expect(box()).toHaveAttribute("placeholder", "Preparing your document…");
    expect(send()).toBeDisabled();
    locked.unmount();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />);
    await screen.findByRole("heading", { name: "Leave" });
    await waitFor(() => expect(box()).toBeEnabled());
    expect(box()).toHaveAttribute("placeholder", "Ask about company policies…");
  });

  it("/knowledge without a chat id keeps the page heading", () => {
    const t = setup();
    renderWithProviders(<KnowledgePage client={t.client} />, {
      route: "/knowledge",
    });
    expect(
      screen.getByRole("heading", { name: "Company Knowledge" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Message" })).toBeNull();
    expect(t.request).not.toHaveBeenCalled();
  });

  it("11 readOnlyNotice renders above the composer; Knowledge unchanged", async () => {
    const t = setup();
    const a = renderWithProviders(
      <ChatWindow
        chatId="c1"
        client={t.client}
        mode="upload"
        composerLock="Document deleted"
        readOnlyNotice="Document deleted"
      />,
    );
    await screen.findByRole("heading", { name: "Leave" });
    const notice = document.querySelector("[data-read-only-notice]");
    expect(notice).not.toBeNull();
    expect(notice).toHaveTextContent("Document deleted");
    const form = box().closest("form") ?? box().parentElement;
    expect(
      (notice as Element).compareDocumentPosition(form as Element) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(box()).toBeDisabled();
    a.unmount();
    renderWithProviders(<ChatWindow chatId="c1" client={t.client} />);
    await screen.findByRole("heading", { name: "Leave" });
    expect(document.querySelector("[data-read-only-notice]")).toBeNull();
  });

  it("12 FS-4.1/FS-4.2 error row: a 409 document_deleted send refetches the chat", async () => {
    const sentence = "This document was deleted, so this chat is read-only.";
    const t = setup({
      streamImpl: () =>
        Promise.reject(new ApiError(409, "document_deleted", sentence)),
      get: async () => ({
        ...detail("c1", []),
        mode: "upload",
        document_id: "d1",
      }),
    });
    const a = renderWithProviders(
      <ChatWindow chatId="c1" client={t.client} mode="upload" />,
    );
    const spy = vi.spyOn(a.queryClient, "invalidateQueries");
    const chatGets = () =>
      t.request.mock.calls.filter(([p]) => p === "/chats/c1").length;
    await ask("My question");
    expect(await screen.findByRole("alert")).toHaveTextContent(sentence);
    expect((box() as HTMLTextAreaElement).value).toBe("My question");
    const after = chatGets();
    await waitFor(() => expect(chatGets()).toBeGreaterThan(1));
    expect(after).toBeGreaterThan(0);
    expect(spy).toHaveBeenCalledWith({ queryKey: ["chats", "upload"] });
    a.unmount();

    const t2 = setup({
      streamImpl: () =>
        Promise.reject(new ApiError(409, "document_not_ready", "Not ready.")),
      get: async () => ({
        ...detail("c1", []),
        mode: "upload",
        document_id: "d1",
      }),
    });
    renderWithProviders(
      <ChatWindow chatId="c1" client={t2.client} mode="upload" />,
    );
    await ask("Again");
    await screen.findByRole("alert");
    const n = t2.request.mock.calls.length;
    await new Promise((r) => setTimeout(r, 50));
    expect(t2.request.mock.calls.length).toBe(n);
  });
});
