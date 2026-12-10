import { describe, expect, it, vi } from "vitest";
import { controlledSse, sseFrame, sseResponse } from "../test/sse";
import type { ApiClient } from "./client";
import { ApiError } from "./errors";
import { getChat, streamMessage, StreamInterruptedError } from "./messages";
import type { ChatDetail, ChatStreamEvent, MessageOut } from "./types";

const doneMsg: MessageOut = {
  id: "m2",
  role: "assistant",
  content: "Hello world",
  status: "complete",
  citations: [],
  created_at: "2026-01-01T00:00:00Z",
};

function fake(stream: ReturnType<typeof vi.fn>, request = vi.fn()) {
  return { request, stream } as unknown as ApiClient;
}
async function collect(
  gen: AsyncGenerator<ChatStreamEvent, void, void>,
): Promise<ChatStreamEvent[]> {
  const out: ChatStreamEvent[] = [];
  for await (const e of gen) out.push(e);
  return out;
}

describe("messages api", () => {
  it("getChat GETs /chats/{id}", async () => {
    const detail = { id: "c/1", messages: [] } as unknown as ChatDetail;
    const request = vi.fn().mockResolvedValue(detail);
    const ac = new AbortController();
    const got = await getChat("c/1", fake(vi.fn(), request), ac.signal);
    expect(request).toHaveBeenCalledWith("/chats/c%2F1", {
      method: "GET",
      signal: ac.signal,
    });
    expect(got).toBe(detail);
  });

  it("AC-3.4-02 streamMessage yields meta, tokens in order, done", async () => {
    const body =
      sseFrame("meta", { message_id: "m2", rewritten_query: null }) +
      sseFrame("token", { text: "Hel" }) +
      sseFrame("token", { text: "lo" }) +
      sseFrame("token", { text: " world" }) +
      sseFrame("done", { message: doneMsg });
    const stream = vi.fn().mockResolvedValue(sseResponse(body));
    const events = await collect(
      streamMessage("c1", "Hi", { client: fake(stream) }),
    );
    expect(stream).toHaveBeenCalledWith(
      "/chats/c1/messages",
      expect.objectContaining({
        method: "POST",
        json: { content: "Hi" },
        headers: { Accept: "text/event-stream" },
      }),
    );
    expect(events).toEqual([
      { type: "meta", message_id: "m2", rewritten_query: null },
      { type: "token", text: "Hel" },
      { type: "token", text: "lo" },
      { type: "token", text: " world" },
      { type: "done", message: doneMsg },
    ]);
  });

  it("FR-3.3-03 not-found turn yields a single done", async () => {
    const m = { ...doneMsg, status: "not_found" as const };
    const stream = vi
      .fn()
      .mockResolvedValue(sseResponse(sseFrame("done", { message: m })));
    const events = await collect(
      streamMessage("c1", "Hi", { client: fake(stream) }),
    );
    expect(events).toEqual([{ type: "done", message: m }]);
  });

  it("error event ends the stream", async () => {
    const body =
      sseFrame("meta", { message_id: "m2", rewritten_query: null }) +
      sseFrame("token", { text: "Part" }) +
      sseFrame("error", { code: "upstream_unavailable", message: "x" }) +
      sseFrame("token", { text: "stray" });
    const stream = vi.fn().mockResolvedValue(sseResponse(body));
    const events = await collect(
      streamMessage("c1", "Hi", { client: fake(stream) }),
    );
    expect(events).toHaveLength(3);
    expect(events[2]).toMatchObject({
      type: "error",
      code: "upstream_unavailable",
    });
  });

  it("a body that ends without done or error throws StreamInterruptedError", async () => {
    const sse = controlledSse();
    sse.push("meta", { message_id: "m2", rewritten_query: null });
    sse.push("token", { text: "a" });
    sse.close();
    const stream = vi.fn().mockResolvedValue(sse.response);
    const got: ChatStreamEvent[] = [];
    const run = async () => {
      for await (const e of streamMessage("c1", "Hi", {
        client: fake(stream),
      }))
        got.push(e);
    };
    await expect(run()).rejects.toBeInstanceOf(StreamInterruptedError);
    expect(got).toHaveLength(2);
  });

  it("malformed JSON throws StreamInterruptedError", async () => {
    const stream = vi
      .fn()
      .mockResolvedValue(sseResponse("event: token\ndata: {oops\n\n"));
    await expect(
      collect(streamMessage("c1", "Hi", { client: fake(stream) })),
    ).rejects.toBeInstanceOf(StreamInterruptedError);
  });

  it("unknown events are skipped", async () => {
    const body =
      sseFrame("token", { text: "a" }) +
      sseFrame("ping", {}) +
      sseFrame("token", { text: "b" }) +
      sseFrame("done", { message: doneMsg });
    const stream = vi.fn().mockResolvedValue(sseResponse(body));
    const events = await collect(
      streamMessage("c1", "Hi", { client: fake(stream) }),
    );
    expect(events.map((e) => e.type)).toEqual(["token", "token", "done"]);
  });

  it("abort rejects with AbortError, not StreamInterruptedError", async () => {
    const sse = controlledSse();
    sse.push("meta", { message_id: "m2", rewritten_query: null });
    const stream = vi.fn().mockResolvedValue(sse.response);
    const ac = new AbortController();
    const gen = streamMessage("c1", "Hi", {
      client: fake(stream),
      signal: ac.signal,
    });
    const first = await gen.next();
    expect(first.value).toMatchObject({ type: "meta" });
    const pending = gen.next();
    ac.abort();
    sse.fail(new DOMException("aborted", "AbortError"));
    const err = await pending.catch((e: unknown) => e);
    expect((err as Error).name).toBe("AbortError");
  });

  it("pre-stream ApiError propagates before any event", async () => {
    const apiErr = new ApiError(404, "not_found", "nope");
    const stream = vi.fn().mockRejectedValue(apiErr);
    const got: ChatStreamEvent[] = [];
    const run = async () => {
      for await (const e of streamMessage("c1", "Hi", {
        client: fake(stream),
      }))
        got.push(e);
    };
    await expect(run()).rejects.toBe(apiErr);
    expect(got).toHaveLength(0);
  });
});
