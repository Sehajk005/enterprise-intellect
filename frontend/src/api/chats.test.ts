import { describe, expect, it, vi } from "vitest";
import type { ApiClient } from "@/api/client";
import { createChat, deleteChat, listChats, renameChat } from "@/api/chats";

function fake(result: unknown) {
  const request = vi.fn(async () => result);
  return { request, client: { request } as unknown as ApiClient };
}

describe("chat wire functions", () => {
  it("1 FR-3.4-01 listChats GETs /chats?mode=kb", async () => {
    const { request, client } = fake([]);
    const signal = new AbortController().signal;
    const out = await listChats("kb", client, signal);
    expect(request).toHaveBeenCalledWith("/chats?mode=kb", {
      method: "GET",
      signal,
    });
    expect(out).toEqual([]);
  });

  it("2 createChat POSTs /chats with mode kb", async () => {
    const { request, client } = fake({ id: "c3" });
    const out = await createChat(client);
    expect(request).toHaveBeenCalledWith("/chats", {
      method: "POST",
      json: { mode: "kb" },
    });
    expect(out).toEqual({ id: "c3" });
  });

  it("3 renameChat PATCHes the encoded id with the title", async () => {
    const { request, client } = fake({ id: "a/b" });
    await renameChat("a/b", "New", client);
    expect(request).toHaveBeenCalledWith("/chats/a%2Fb", {
      method: "PATCH",
      json: { title: "New" },
    });
  });

  it("4 deleteChat DELETEs the encoded id", async () => {
    const { request, client } = fake(undefined);
    await expect(deleteChat("a/b", client)).resolves.toBeUndefined();
    expect(request).toHaveBeenCalledWith("/chats/a%2Fb", { method: "DELETE" });
  });
});
