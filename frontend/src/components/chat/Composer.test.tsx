import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Composer } from "./Composer";

function Harness({
  onSubmit,
  disabled = false,
  initial = "",
}: {
  onSubmit: (value: string) => void;
  disabled?: boolean;
  initial?: string;
}) {
  const [value, setValue] = useState(initial);
  return (
    <Composer
      value={value}
      onChange={setValue}
      onSubmit={() => onSubmit(value)}
      disabled={disabled}
    />
  );
}
const box = () => screen.getByRole("textbox", { name: "Message" });
const send = () => screen.getByRole("button", { name: "Send message" });

describe("Composer", () => {
  it("FR-3.4-02 Enter sends, Shift+Enter adds a new line", async () => {
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    render(<Harness onSubmit={onSubmit} />);
    await user.click(box());
    await user.keyboard("a{Shift>}{Enter}{/Shift}b");
    expect(onSubmit).not.toHaveBeenCalled();
    await user.keyboard("{Enter}");
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith("a\nb");
  });

  it("FR-3.4-02 blank input cannot be sent", async () => {
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    render(<Harness onSubmit={onSubmit} initial="   " />);
    expect(send()).toBeDisabled();
    await user.click(box());
    await user.keyboard("{Enter}");
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("edge over 2,000 characters: counter red and Send disabled", async () => {
    const onSubmit = vi.fn();
    const user = userEvent.setup();
    render(<Harness onSubmit={onSubmit} />);
    await user.click(box());
    await user.paste("a".repeat(1800));
    expect(screen.queryByText(/ \/ 2,000/)).toBeNull();
    await user.keyboard("b");
    const counter = screen.getByText("1,801 / 2,000");
    expect(box()).toHaveAttribute("aria-describedby", counter.id);
    await user.paste("c".repeat(200));
    const over = screen.getByText("2,001 / 2,000");
    expect(over).toHaveAttribute("data-over-limit");
    expect(over).toHaveClass("text-danger");
    expect(send()).toBeDisabled();
    await user.keyboard("{Enter}");
    expect(onSubmit).not.toHaveBeenCalled();
    await user.keyboard("{Backspace}");
    expect(send()).toBeEnabled();
  });

  it("Enter while composing (IME) does not send", () => {
    const onSubmit = vi.fn();
    render(<Harness onSubmit={onSubmit} initial="hello" />);
    fireEvent.keyDown(box(), { key: "Enter", isComposing: true });
    fireEvent.keyDown(box(), { key: "Enter", keyCode: 229 });
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("disabled locks the textarea and Send", () => {
    render(<Harness onSubmit={vi.fn()} disabled initial="hi" />);
    expect(box()).toBeDisabled();
    expect(send()).toBeDisabled();
  });
});
