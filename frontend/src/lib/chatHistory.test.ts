import { describe, expect, it } from "vitest";
import type { ChatSummary } from "@/api/types";
import { groupChatsByDate, titleToSave } from "@/lib/chatHistory";

const NOW = new Date(2026, 11, 9, 15, 0, 0);

function chat(id: string, at: Date): ChatSummary {
  return {
    id,
    mode: "kb",
    title: id,
    document_id: null,
    document_status: null,
    updated_at: at.toISOString(),
  };
}

describe("groupChatsByDate", () => {
  it("5 buckets Today / Yesterday / Previous 7 days / Older", () => {
    const chats = [
      chat("t1", new Date(2026, 11, 9, 9, 0)),
      chat("t2", new Date(2026, 11, 9, 8, 0)),
      chat("y", new Date(2026, 11, 8, 23, 59)),
      chat("p3", new Date(2026, 11, 6, 12, 0)),
      chat("p7", new Date(2026, 11, 2, 0, 0)),
      chat("o8", new Date(2026, 11, 1, 12, 0)),
    ];
    const groups = groupChatsByDate(chats, NOW);
    expect(groups.map((g) => g.label)).toEqual([
      "Today",
      "Yesterday",
      "Previous 7 days",
      "Older",
    ]);
    expect(groups.map((g) => g.chats.map((c) => c.id))).toEqual([
      ["t1", "t2"],
      ["y"],
      ["p3", "p7"],
      ["o8"],
    ]);
  });

  it("6 omits empty groups and returns [] for no chats", () => {
    expect(groupChatsByDate([], NOW)).toEqual([]);
    const groups = groupChatsByDate(
      [chat("o", new Date(2026, 10, 1, 12, 0))],
      NOW,
    );
    expect(groups.map((g) => g.label)).toEqual(["Older"]);
  });
});

describe("titleToSave", () => {
  it("7 trims, ignores empty and unchanged", () => {
    expect(titleToSave("  New  ", "Old")).toBe("New");
    expect(titleToSave("   ", "Old")).toBeNull();
    expect(titleToSave("Old ", "Old")).toBeNull();
  });
});
