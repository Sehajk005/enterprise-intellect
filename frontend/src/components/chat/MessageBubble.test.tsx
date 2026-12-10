import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Citation, MessageOut } from "@/api/types";
import { MessageBubble } from "./MessageBubble";

const PDF: Citation = {
  document_id: "d1",
  filename: "HR_Leave_Policy_v2.pdf",
  page: 4,
  section: "Annual leave",
  chunk_index: 3,
  score: 0.82,
};
const TXT: Citation = {
  document_id: "d2",
  filename: "Remote_Work_Guidelines.txt",
  page: null,
  section: "Eligibility",
  chunk_index: 0,
  score: 0.77,
};
function m(p: Partial<MessageOut>): MessageOut {
  return {
    id: "m1",
    role: "assistant",
    content: "",
    status: "complete",
    citations: [],
    created_at: "2026-01-01T00:00:00Z",
    ...p,
  } as MessageOut;
}
const NOT_FOUND = "I couldn't find this in the company documents.";

const KB_EMPTY =
  "The company knowledge base is empty. Ask your admin to add documents.";
const UNAVAILABLE =
  "The assistant is temporarily unavailable, please try again.";

describe("MessageBubble 3.4.4 states", () => {
  function expectMuted(container: HTMLElement, text: string) {
    const root = container.querySelector(
      '[data-state="not-found"]',
    ) as HTMLElement;
    expect(root).not.toBeNull();
    expect(root.className).toContain("text-fg-muted");
    expect(root.className).toContain("font-serif");
    expect(root.textContent?.trim()).toBe(text);
    expect(root.querySelectorAll("svg")).toHaveLength(1);
    expect(root.querySelector("svg")?.getAttribute("aria-hidden")).toBe("true");
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
    expect(container.querySelector("[data-markdown]")).toBeNull();
  }

  it("AC-3.4-04 not found renders a muted bubble with an info icon and no chips", () => {
    const onRetry = vi.fn();
    const { container } = render(
      <MessageBubble
        message={m({
          content: NOT_FOUND,
          status: "not_found",
          citations: [PDF],
        })}
        retryQuestion="Q"
        onRetry={onRetry}
      />,
    );
    expectMuted(container, NOT_FOUND);
    expect(onRetry).not.toHaveBeenCalled();
  });

  it("AC-3.4-04 KB empty renders in the same muted bubble", () => {
    const { container } = render(
      <MessageBubble message={m({ content: KB_EMPTY, status: "not_found" })} />,
    );
    expectMuted(container, KB_EMPTY);
  });

  it("NFR-3.4-01 not-found content with HTML renders as text", () => {
    const html = "<img src=x onerror=alert(1)><script>x</script>";
    const { container } = render(
      <MessageBubble message={m({ content: html, status: "not_found" })} />,
    );
    expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
    expect(container.textContent).toContain("<script>x</script>");
    expect(container.querySelector("img, script")).toBeNull();
  });

  it("AC-3.4-04 service down shows the unavailable text and Retry", async () => {
    const onRetry = vi.fn();
    const user = userEvent.setup();
    const msg = m({ content: "", status: "error" });
    const { container, rerender } = render(
      <MessageBubble
        message={msg}
        retryQuestion="What is the leave policy?"
        onRetry={onRetry}
      />,
    );
    expect(screen.getByText(UNAVAILABLE)).toBeInTheDocument();
    expect(container.querySelector('[data-state="error"]')).not.toBeNull();
    const btn = screen.getByRole("button", { name: "Retry" });
    expect(btn.className).toContain("h-8");
    expect(btn.className).toContain("pointer-coarse:h-11");
    await user.click(btn);
    expect(onRetry).toHaveBeenCalledTimes(1);
    expect(onRetry).toHaveBeenCalledWith("What is the leave policy?");
    rerender(
      <MessageBubble
        message={msg}
        retryQuestion="What is the leave policy?"
        onRetry={onRetry}
        retryDisabled
      />,
    );
    const d = screen.getByRole("button", { name: "Retry" });
    expect(d).toBeDisabled();
    await user.click(d);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("AC-3.4-04 stream cut keeps the partial, Answer interrupted and Retry, in that order", () => {
    const { container } = render(
      <MessageBubble
        message={m({ content: "**Part**", status: "error", citations: [PDF] })}
        retryQuestion="Q"
        onRetry={() => {}}
      />,
    );
    const strong = container.querySelector("strong") as HTMLElement;
    expect(strong.textContent).toBe("Part");
    const notice = screen.getByText("Answer interrupted");
    const btn = screen.getByRole("button", { name: "Retry" });
    const F = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(strong.compareDocumentPosition(notice) & F).toBeTruthy();
    expect(notice.compareDocumentPosition(btn) & F).toBeTruthy();
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
  });

  it("Retry only on error answers that have a question and a handler", () => {
    const spy = vi.fn();
    const { unmount: u1 } = render(
      <MessageBubble message={m({ status: "error" })} retryQuestion="Q" />,
    );
    expect(screen.queryByRole("button")).toBeNull();
    u1();
    const { unmount: u2 } = render(
      <MessageBubble
        message={m({ status: "error" })}
        retryQuestion={null}
        onRetry={spy}
      />,
    );
    expect(screen.queryByRole("button")).toBeNull();
    u2();
    const { unmount: u3 } = render(
      <MessageBubble
        message={m({ content: "A" })}
        retryQuestion="Q"
        onRetry={spy}
      />,
    );
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    u3();
    render(
      <MessageBubble
        message={m({ role: "user", content: "Q" })}
        retryQuestion="Q"
        onRetry={spy}
      />,
    );
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("MessageBubble markdown and citations", () => {
  it("FR-3.4-04 a complete answer renders markdown with chips directly under it; user and live bubbles stay plain text", () => {
    const { container, unmount } = render(
      <MessageBubble
        message={m({
          content: "**Annual** leave is 22 days.",
          citations: [PDF, TXT],
        })}
      />,
    );
    expect(container.querySelector("strong")?.textContent).toBe("Annual");
    const md = container.querySelector("[data-markdown]") as HTMLElement;
    const list = screen.getByRole("list", { name: "Sources" });
    expect(
      md.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      screen.getByRole("button", {
        name: "HR_Leave_Policy_v2.pdf · p. 4 · Annual leave",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "Remote_Work_Guidelines.txt · Eligibility",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Answer interrupted")).toBeNull();
    unmount();

    const u = render(
      <MessageBubble
        message={m({ role: "user", content: "**x** <script>y</script>" })}
      />,
    );
    expect(u.container.textContent).toBe("**x** <script>y</script>");
    expect(u.container.querySelector("strong, script")).toBeNull();
    u.unmount();

    const live = render(<MessageBubble live content="**bold** <b>x</b>" />);
    expect(live.container.textContent).toBe("**bold** <b>x</b>");
    expect(live.container.querySelector("strong, b")).toBeNull();
    expect(live.container.querySelector("[data-markdown]")).toBeNull();
    expect(live.container.querySelector("[data-caret]")).not.toBeNull();
  });

  it("EV-13 not_found shows the fixed reply and no chips", () => {
    const { container } = render(
      <MessageBubble
        message={m({
          content: NOT_FOUND,
          status: "not_found",
          citations: [PDF],
        })}
      />,
    );
    expect(container.textContent?.trim()).toBe(NOT_FOUND);
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("an error answer renders its partial markdown, the notice and no chips", () => {
    const { container, unmount } = render(
      <MessageBubble
        message={m({ content: "**Part**", status: "error", citations: [PDF] })}
      />,
    );
    expect(container.querySelector("strong")?.textContent).toBe("Part");
    expect(screen.getByText("Answer interrupted")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
    unmount();
    const e = render(
      <MessageBubble message={m({ content: "", status: "error" })} />,
    );
    expect(
      screen.getByText(
        "The assistant is temporarily unavailable, please try again.",
      ),
    ).toBeInTheDocument();
    expect(e.container.querySelector("[data-markdown]")).toBeNull();
  });

  it("a complete answer with no citations has no Sources list", () => {
    const { container } = render(
      <MessageBubble message={m({ content: "Hello", citations: [] })} />,
    );
    expect(container.querySelector("[data-markdown]")).not.toBeNull();
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
  });

  it("UI-spec checks 2, 7 and 16: block spacing, answer container and no off-scale spacing", () => {
    const content = [
      "# Heading",
      "",
      "Paragraph with `code` and [a link](https://example.com).",
      "",
      "- one",
      "- two",
      "",
      "```",
      "npm test",
      "```",
      "",
      "> quote",
    ].join("\n");
    const { container } = render(
      <MessageBubble message={m({ content, citations: [PDF, TXT] })} />,
    );
    const md = container.querySelector("[data-markdown]") as HTMLElement;
    expect(md.className).toContain("space-y-4");
    const root = container.firstElementChild as HTMLElement;
    expect(root.className).not.toMatch(/whitespace-pre/);
    const list = screen.getByRole("list", { name: "Sources" });
    expect(list.className).toContain("mt-3");
    expect(list.className).toContain("gap-2");
    const stripVariants = (t: string) => {
      let depth = 0;
      let cut = -1;
      for (let i = 0; i < t.length; i++) {
        if (t[i] === "[") depth++;
        else if (t[i] === "]") depth--;
        else if (t[i] === ":" && depth === 0) cut = i;
      }
      return t.slice(cut + 1);
    };
    const re =
      /^-?(p|px|py|pt|pr|pb|pl|m|mx|my|mt|mr|mb|ml|gap|gap-x|gap-y|space-x|space-y)-(.+)$/;
    const allowed = new Set(["0", "1", "2", "3", "4", "6", "8", "12", "16"]);
    const bad: string[] = [];
    for (const el of [root, ...Array.from(root.querySelectorAll("*"))]) {
      const cls = el.getAttribute("class") ?? "";
      for (const raw of cls.split(/\s+/).filter(Boolean)) {
        const mt = re.exec(stripVariants(raw));
        if (mt && !allowed.has(mt[2])) bad.push(raw);
      }
    }
    expect(bad).toEqual([]);
  });
});
