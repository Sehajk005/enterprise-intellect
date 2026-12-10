import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AuthContext, type AuthContextValue } from "@/auth/AuthContext";
import { EXAMPLE_QUESTIONS } from "@/lib/emptyChat";
import { EmptyChat } from "./EmptyChat";

const auth = {
  status: "authenticated",
  user: { email: "priya.sharma@orbitra.example" },
} as unknown as AuthContextValue;

describe("EmptyChat", () => {
  it("AC-3.4-04 empty chat renders greeting, hint, composer slot and 3 examples", () => {
    render(
      <AuthContext.Provider value={auth}>
        <EmptyChat onExample={() => {}} now={new Date(2026, 0, 5, 14, 0)}>
          <textarea aria-label="Message" />
        </EmptyChat>
      </AuthContext.Provider>,
    );
    const h = screen.getByRole("heading", {
      level: 2,
      name: "Good afternoon, Priya",
    });
    const hint = screen.getByText("Ask anything about company policies.");
    const box = screen.getByRole("textbox", { name: "Message" });
    const list = screen.getByRole("list", { name: "Example questions" });
    const buttons = within(list).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual([...EXAMPLE_QUESTIONS]);
    const F = Node.DOCUMENT_POSITION_FOLLOWING;
    expect(h.compareDocumentPosition(hint) & F).toBeTruthy();
    expect(hint.compareDocumentPosition(box) & F).toBeTruthy();
    expect(box.compareDocumentPosition(list) & F).toBeTruthy();
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  });

  it("FR-3.4-05 an example click or Enter calls onExample with its text", async () => {
    const spy = vi.fn();
    const user = userEvent.setup();
    const { rerender } = render(
      <EmptyChat onExample={spy}>
        <span />
      </EmptyChat>,
    );
    await user.click(
      screen.getByRole("button", { name: EXAMPLE_QUESTIONS[1] }),
    );
    expect(spy).toHaveBeenLastCalledWith(EXAMPLE_QUESTIONS[1]);
    screen.getByRole("button", { name: EXAMPLE_QUESTIONS[2] }).focus();
    await user.keyboard("{Enter}");
    expect(spy).toHaveBeenLastCalledWith(EXAMPLE_QUESTIONS[2]);
    expect(spy).toHaveBeenCalledTimes(2);
    rerender(
      <EmptyChat onExample={spy} disabled>
        <span />
      </EmptyChat>,
    );
    const b = screen.getByRole("button", { name: EXAMPLE_QUESTIONS[0] });
    expect(b).toBeDisabled();
    await user.click(b);
    expect(spy).toHaveBeenCalledTimes(2);
  });

  it("empty chat renders without an auth provider", () => {
    render(
      <EmptyChat onExample={() => {}} now={new Date(2026, 0, 5, 9, 0)}>
        <span />
      </EmptyChat>,
    );
    expect(
      screen.getByRole("heading", { level: 2, name: "Good morning" }),
    ).toBeInTheDocument();
  });
});
