import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { DeleteDocumentDialog } from "./DeleteDocumentDialog";

const DOC = { filename: "HR_Leave_Policy.pdf" };

describe("DeleteDocumentDialog", () => {
  it("DL1 AC-2.5-04 the confirmation names the file", async () => {
    const user = userEvent.setup();
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <DeleteDocumentDialog
        document={DOC}
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );
    const d = screen.getByRole("dialog", {
      name: "Delete HR_Leave_Policy.pdf?",
    });
    expect(within(d).getByText("This can't be undone.")).toBeInTheDocument();
    const buttons = within(d).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual(["Cancel", "Delete"]);
    await user.click(within(d).getByRole("button", { name: "Delete" }));
    expect(onConfirm).toHaveBeenCalledTimes(1);
    expect(onCancel).not.toHaveBeenCalled();
  });

  it("DL2 Cancel and Esc cancel", async () => {
    const user = userEvent.setup();
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <DeleteDocumentDialog
        document={DOC}
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onCancel).toHaveBeenCalledTimes(1);
    await user.keyboard("{Escape}");
    expect(onCancel).toHaveBeenCalledTimes(2);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("DL3 NFR-2.5-01 busy state disables both buttons and ignores Esc", async () => {
    const user = userEvent.setup();
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <DeleteDocumentDialog
        document={DOC}
        busy
        onConfirm={onConfirm}
        onCancel={onCancel}
      />,
    );
    const del = screen.getByRole("button", { name: "Deleting…" });
    expect(del).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    await user.keyboard("{Escape}");
    await user.click(del);
    expect(onCancel).not.toHaveBeenCalled();
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("DL4 NFR-2.5-01 a failure message shows in an alert", () => {
    const msg = "The assistant is temporarily unavailable, please try again.";
    const { rerender } = render(
      <DeleteDocumentDialog
        document={DOC}
        message={msg}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent(msg);
    rerender(
      <DeleteDocumentDialog
        document={DOC}
        message={null}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("DL5 is closed when document is null", () => {
    render(
      <DeleteDocumentDialog
        document={null}
        onConfirm={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
