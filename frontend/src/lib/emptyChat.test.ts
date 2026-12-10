import { describe, expect, it } from "vitest";
import {
  EMPTY_CHAT_HINT,
  EXAMPLE_QUESTIONS,
  EXAMPLES_LABEL,
  firstNameFromEmail,
  greeting,
  timeOfDay,
} from "./emptyChat";
import { canSend } from "./chatMessages";

const at = (h: number, m = 0) => new Date(2026, 0, 5, h, m, 0);

describe("emptyChat", () => {
  it("timeOfDay buckets", () => {
    expect(timeOfDay(at(4, 59))).toBe("evening");
    expect(timeOfDay(at(5, 0))).toBe("morning");
    expect(timeOfDay(at(11, 59))).toBe("morning");
    expect(timeOfDay(at(12, 0))).toBe("afternoon");
    expect(timeOfDay(at(17, 59))).toBe("afternoon");
    expect(timeOfDay(at(18, 0))).toBe("evening");
    expect(timeOfDay(at(23, 30))).toBe("evening");
  });

  it("FR-3.4-05 greeting uses the email first name", () => {
    expect(firstNameFromEmail("priya.sharma@orbitra.example")).toBe("Priya");
    expect(firstNameFromEmail("PRIYA@x.io")).toBe("Priya");
    expect(firstNameFromEmail("user_a@example.com")).toBe("User");
    expect(firstNameFromEmail("12345@x.io")).toBeNull();
    expect(firstNameFromEmail("")).toBeNull();
    expect(firstNameFromEmail(null)).toBeNull();
    expect(firstNameFromEmail(undefined)).toBeNull();
    expect(greeting("priya.sharma@orbitra.example", at(14))).toBe(
      "Good afternoon, Priya",
    );
    expect(greeting(null, at(9))).toBe("Good morning");
  });

  it("FR-3.4-05 hint and exactly 3 example questions", () => {
    expect(EMPTY_CHAT_HINT).toBe("Ask anything about company policies.");
    expect(EXAMPLES_LABEL).toBe("Example questions");
    expect(EXAMPLE_QUESTIONS).toEqual([
      "How many days of casual leave do employees get?",
      "What are the core hours for remote work?",
      "How soon must I report a security incident?",
    ]);
    expect(new Set(EXAMPLE_QUESTIONS).size).toBe(3);
    for (const q of EXAMPLE_QUESTIONS) expect(canSend(q)).toBe(true);
  });
});
