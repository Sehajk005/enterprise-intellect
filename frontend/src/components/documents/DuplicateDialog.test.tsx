import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { DocumentOut, DuplicateConflict } from "@/api/types";
import { DuplicateDialog, type DuplicateDialogProps } from "./DuplicateDialog";

function doc(over: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id: "d1",
    filename: "HR_Leave_Policy.pdf",
    scope: "kb",
    status: "ready",
    error_message: null,
    category: "HR",
    effective_date: null,
    version: 1,
    page_count: 3,
    uploaded_by_email: "admin@example.com",
    chat_id: null,
    created_at: "2026-12-01T12:00:00Z",
    ...over,
  };
}

function nameConflict(
  over: Partial<DuplicateConflict> = {},
): DuplicateConflict {
  return {
    kind: "duplicate_name",
    existing: doc(),
    allowed_actions: ["replace", "keep_both", "cancel"],
    suggested_filename: "HR_Leave_Policy (2).pdf",
    ...over,
  };
}

function identicalConflict(): DuplicateConflict {
  return {
    kind: "duplicate_identical",
    existing: doc(),
    allowed_actions: ["cancel"],
    suggested_filename: null,
  };
}

function setup(props: Partial<DuplicateDialogProps> = {}) {
  const onResolve = vi.fn();
  const onCancel = vi.fn();
  const all: DuplicateDialogProps = {
    conflict: nameConflict(),
    onResolve,
    onCancel,
    ...props,
  };
  const utils = render(<DuplicateDialog {...all} />);
  const redo = (next: Partial<DuplicateDialogProps>) =>
    utils.rerender(<DuplicateDialog {...all} {...next} />);
  const user = userEvent.setup();
  return { onResolve, onCancel, redo, user };
}

const nameField = () =>
  screen.getByLabelText("New file name") as HTMLInputElement;

describe("DuplicateDialog", () => {
  it("DD1 AC-2.5-03 identical 409 shows only Cancel", async () => {
    const s = setup({ conflict: identicalConflict() });
    const d = screen.getByRole("dialog", {
      name: "This exact file is already uploaded",
    });
    const buttons = within(d).getAllByRole("button");
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveTextContent("Cancel");
    expect(within(d).queryByRole("radio")).toBeNull();
    expect(within(d).queryByRole("textbox")).toBeNull();
    await s.user.click(buttons[0]);
    expect(s.onCancel).toHaveBeenCalledTimes(1);
    expect(s.onResolve).not.toHaveBeenCalled();
  });

  it("DD2 AC-2.5-03 name 409 shows three options", () => {
    setup();
    const d = screen.getByRole("dialog", {
      name: "A file named HR_Leave_Policy.pdf already exists",
    });
    expect(within(d).getByRole("radio", { name: "Replace" })).not.toBeChecked();
    expect(
      within(d).getByRole("radio", { name: "Keep both" }),
    ).not.toBeChecked();
    expect(within(d).getByRole("button", { name: "Cancel" })).toBeEnabled();
    expect(within(d).getByRole("button", { name: "Continue" })).toBeDisabled();
    expect(screen.queryByLabelText("New file name")).toBeNull();
  });

  it("DD3 AC-2.5-03 / FR-2.5-04 Keep both shows the editable suggestion and sends the edited name", async () => {
    const s = setup();
    await s.user.click(screen.getByRole("radio", { name: "Keep both" }));
    expect(nameField()).toHaveValue("HR_Leave_Policy (2).pdf");
    await s.user.clear(nameField());
    await s.user.type(nameField(), "  Leave Policy 2026.pdf  ");
    await s.user.click(screen.getByRole("button", { name: "Continue" }));
    expect(s.onResolve).toHaveBeenCalledTimes(1);
    expect(s.onResolve).toHaveBeenCalledWith({
      action: "keep_both",
      newFilename: "Leave Policy 2026.pdf",
    });
  });

  it("DD4 FR-2.5-04 Replace sends replace", async () => {
    const s = setup();
    await s.user.click(screen.getByRole("radio", { name: "Replace" }));
    expect(screen.queryByLabelText("New file name")).toBeNull();
    await s.user.click(screen.getByRole("button", { name: "Continue" }));
    expect(s.onResolve).toHaveBeenCalledWith({ action: "replace" });
  });

  it("DD5 blank Keep-both name is blocked", async () => {
    const s = setup();
    await s.user.click(screen.getByRole("radio", { name: "Keep both" }));
    await s.user.clear(nameField());
    await s.user.type(nameField(), "   ");
    await s.user.click(screen.getByRole("button", { name: "Continue" }));
    const msg = screen.getByText("Enter a file name");
    expect(nameField()).toHaveAttribute("aria-invalid", "true");
    expect(nameField().getAttribute("aria-describedby")).toContain(msg.id);
    expect(nameField()).toHaveFocus();
    expect(s.onResolve).not.toHaveBeenCalled();
  });

  it("DD6 FS-2.4 row: only the allowed actions are offered", () => {
    setup({
      conflict: nameConflict({ allowed_actions: ["keep_both", "cancel"] }),
    });
    expect(screen.queryByRole("radio", { name: "Replace" })).toBeNull();
    expect(screen.getByRole("radio", { name: "Keep both" })).toBeChecked();
    expect(nameField()).toHaveValue("HR_Leave_Policy (2).pdf");
    expect(screen.getByRole("button", { name: "Continue" })).toBeEnabled();
  });

  it("DD7 Edge: a new conflict resets the name to the new suggestion; message shows", async () => {
    const s = setup();
    await s.user.click(screen.getByRole("radio", { name: "Keep both" }));
    await s.user.clear(nameField());
    await s.user.type(nameField(), "Mine.pdf");
    const b = nameConflict({
      existing: doc({ filename: "Mine.pdf" }),
      suggested_filename: "Mine (2).pdf",
      allowed_actions: ["keep_both", "cancel"],
    });
    s.redo({ conflict: b, message: "A file with this name already exists." });
    expect(
      screen.getByRole("dialog", {
        name: "A file named Mine.pdf already exists",
      }),
    ).toBeInTheDocument();
    expect(nameField()).toHaveValue("Mine (2).pdf");
    expect(screen.getByRole("alert")).toHaveTextContent(
      "A file with this name already exists.",
    );
    await s.user.clear(nameField());
    await s.user.type(nameField(), "Edited.pdf");
    s.redo({ conflict: b, message: null });
    expect(nameField()).toHaveValue("Edited.pdf");
  });

  it("DD8 NFR-2.5-01 busy state", async () => {
    const s = setup();
    await s.user.click(screen.getByRole("radio", { name: "Keep both" }));
    s.redo({ busy: true });
    const btn = screen.getByRole("button", { name: "Uploading…" });
    expect(btn).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    expect(screen.getByRole("radio", { name: "Replace" })).toBeDisabled();
    expect(screen.getByRole("radio", { name: "Keep both" })).toBeDisabled();
    expect(nameField()).toBeDisabled();
    await s.user.keyboard("{Escape}");
    await s.user.click(btn);
    expect(s.onCancel).not.toHaveBeenCalled();
    expect(s.onResolve).not.toHaveBeenCalled();
    s.redo({ busy: false });
    await s.user.keyboard("{Escape}");
    expect(s.onCancel).toHaveBeenCalledTimes(1);
  });

  it("DD9 NFR-2.5-01 the failure message is plain and in an alert", () => {
    const text = "Can't reach the server. Check your connection and try again.";
    const s = setup({ message: text });
    expect(screen.getByRole("alert")).toHaveTextContent(text);
    expect(screen.getByRole("alert").textContent).toBe(text);
    s.redo({ message: null });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("DD10 null suggestion leaves the field empty and blocks Continue", async () => {
    const s = setup({ conflict: nameConflict({ suggested_filename: null }) });
    await s.user.click(screen.getByRole("radio", { name: "Keep both" }));
    expect(nameField()).toHaveValue("");
    await s.user.click(screen.getByRole("button", { name: "Continue" }));
    expect(screen.getByText("Enter a file name")).toBeInTheDocument();
    expect(s.onResolve).not.toHaveBeenCalled();
  });
});
