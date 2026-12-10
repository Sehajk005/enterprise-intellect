import { describe, expect, it } from "vitest";
import {
  ANSWER_INTERRUPTED_LABEL,
  ASSISTANT_UNAVAILABLE_MESSAGE,
  assistantNotice,
  canSend,
  counterLabel,
  countChars,
  isOverLimit,
  precedingQuestion,
  RETRY_LABEL,
} from "./chatMessages";

describe("precedingQuestion", () => {
  it("edge Retry: precedingQuestion finds the question of a failed answer", () => {
    const msgs = [
      { role: "user", content: "Q1" },
      { role: "assistant", content: "A1" },
      { role: "user", content: "Q2" },
      { role: "assistant", content: "" },
    ] as const;
    expect(precedingQuestion(msgs, 3)).toBe("Q2");
    expect(precedingQuestion(msgs, 1)).toBe("Q1");
    expect(
      precedingQuestion([{ role: "assistant", content: "" }], 0),
    ).toBeNull();
    expect(RETRY_LABEL).toBe("Retry");
  });
});

describe("chatMessages", () => {
  it("countChars counts code points", () => {
    expect("a😀".length).toBe(3);
    expect(countChars("a😀")).toBe(2);
  });

  it("FR-3.4-02 canSend enforces 1-2,000 characters", () => {
    expect(canSend("")).toBe(false);
    expect(canSend("  \n ")).toBe(false);
    expect(canSend("a")).toBe(true);
    expect(canSend("a".repeat(2000))).toBe(true);
    expect(canSend("a".repeat(2001))).toBe(false);
    expect(canSend("😀".repeat(2000))).toBe(true);
  });

  it("edge over-2,000 counter", () => {
    expect(counterLabel("a".repeat(1800))).toBeNull();
    expect(counterLabel("a".repeat(1801))).toBe("1,801 / 2,000");
    expect(isOverLimit("a".repeat(2000))).toBe(false);
    expect(isOverLimit("a".repeat(2001))).toBe(true);
  });

  it("assistantNotice wording", () => {
    expect(assistantNotice({ status: "error", content: "" })).toBe(
      ASSISTANT_UNAVAILABLE_MESSAGE,
    );
    expect(ASSISTANT_UNAVAILABLE_MESSAGE).toBe(
      "The assistant is temporarily unavailable, please try again.",
    );
    expect(assistantNotice({ status: "error", content: "Part" })).toBe(
      ANSWER_INTERRUPTED_LABEL,
    );
    expect(ANSWER_INTERRUPTED_LABEL).toBe("Answer interrupted");
    expect(assistantNotice({ status: "complete", content: "x" })).toBeNull();
    expect(assistantNotice({ status: "not_found", content: "x" })).toBeNull();
  });
});
