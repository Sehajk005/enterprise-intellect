import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError, GENERIC_ERROR_MESSAGE } from "@/api/errors";
import { PasskeyDialog } from "./PasskeyDialog";

type Props = Parameters<typeof PasskeyDialog>[0];

function setup(over: Partial<Props> = {}) {
  const props: Props = {
    open: true,
    mode: "unlock",
    onSubmit: vi.fn(async () => undefined),
    onCancel: vi.fn(),
    ...over,
  };
  const utils = render(<PasskeyDialog {...props} />);
  return { props, user: userEvent.setup(), ...utils };
}

describe("PasskeyDialog", () => {
  it("8 FR-1.7-05 set mode shows 'Set your admin passkey' with two fields and validates", async () => {
    const { props, user } = setup({ mode: "set" });
    expect(
      screen.getByRole("dialog", { name: "Set your admin passkey" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Passkey")).toBeInTheDocument();
    expect(screen.getByLabelText("Confirm passkey")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    await user.type(screen.getByLabelText("Passkey"), "short");
    await user.type(screen.getByLabelText("Confirm passkey"), "short");
    await user.click(screen.getByRole("button", { name: "Set passkey" }));
    expect(
      screen.getByText("Passkey must be at least 8 characters"),
    ).toBeInTheDocument();
    expect(props.onSubmit).not.toHaveBeenCalled();
    await user.clear(screen.getByLabelText("Passkey"));
    await user.clear(screen.getByLabelText("Confirm passkey"));
    await user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await user.type(screen.getByLabelText("Confirm passkey"), "pk-12346");
    await user.click(screen.getByRole("button", { name: "Set passkey" }));
    expect(screen.getByText("Passkeys do not match")).toBeInTheDocument();
    expect(props.onSubmit).not.toHaveBeenCalled();
  });

  it("9 FR-1.7-05 unlock mode shows 'Enter admin passkey' with one field", async () => {
    const { props, user } = setup();
    expect(
      screen.getByRole("dialog", { name: "Enter admin passkey" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Passkey")).toBeInTheDocument();
    expect(screen.queryByLabelText("Confirm passkey")).toBeNull();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Unlock" }));
    expect(screen.getByText("Enter your passkey")).toBeInTheDocument();
    expect(props.onSubmit).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await user.click(screen.getByRole("button", { name: "Unlock" }));
    expect(props.onSubmit).toHaveBeenCalledTimes(1);
    expect(props.onSubmit).toHaveBeenCalledWith("pk-12345");
  });

  it("10 NFR-1.7-02 submit shows a loading state and runs once", async () => {
    const onSubmit = vi.fn(() => new Promise<void>(() => {}));
    const { user, unmount } = setup({ onSubmit });
    await user.type(screen.getByLabelText("Passkey"), "pk-12345{Enter}");
    await user.keyboard("{Enter}");
    expect(onSubmit).toHaveBeenCalledTimes(1);
    const btn = screen.getByRole("button", { name: /Unlocking…/ });
    expect(btn).toBeDisabled();
    expect(screen.getByLabelText("Passkey")).toBeDisabled();
    unmount();
    const onSubmit2 = vi.fn(() => new Promise<void>(() => {}));
    const s = setup({ mode: "set", onSubmit: onSubmit2 });
    await s.user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await s.user.type(screen.getByLabelText("Confirm passkey"), "pk-12345");
    await s.user.click(screen.getByRole("button", { name: "Set passkey" }));
    expect(
      screen.getByRole("button", { name: /Setting passkey…/ }),
    ).toBeDisabled();
    expect(onSubmit2).toHaveBeenCalledTimes(1);
  });

  it("11 Error row: wrong passkey shows 'Incorrect passkey (3 attempts left)'", async () => {
    const onSubmit = vi.fn(async () => {
      throw new ApiError(
        401,
        "invalid_credentials",
        "Incorrect passkey (3 attempts left)",
        "r",
        {
          attempts_left: 3,
        },
      );
    });
    const { user } = setup({ onSubmit });
    await user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await user.click(screen.getByRole("button", { name: "Unlock" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^Incorrect passkey \(3 attempts left\)$/,
    );
    expect(screen.queryByText("Email or password is incorrect")).toBeNull();
    expect(screen.getByRole("button", { name: "Unlock" })).toBeEnabled();
  });

  it("12 AC-1.7-04 admin_locked renders 'Admin Mode is locked for 15 minutes.'", async () => {
    const onSubmit = vi.fn(async () => {
      throw new ApiError(
        423,
        "admin_locked",
        "Admin Mode is locked for 15 minutes.",
      );
    });
    const { user } = setup({ onSubmit });
    await user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await user.click(screen.getByRole("button", { name: "Unlock" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /^Admin Mode is locked for 15 minutes\.$/,
    );
  });

  it("13 Error row: any other API error shows its message, never raw JSON", async () => {
    const cases: Array<[unknown, string]> = [
      [
        new ApiError(
          429,
          "rate_limited",
          "Too many attempts, try again shortly.",
        ),
        "Too many attempts, try again shortly.",
      ],
      [
        new ApiError(502, "http_error", GENERIC_ERROR_MESSAGE),
        GENERIC_ERROR_MESSAGE,
      ],
      [new Error('{"error":1}'), GENERIC_ERROR_MESSAGE],
    ];
    for (const [err, text] of cases) {
      const onSubmit = vi.fn(async () => {
        throw err;
      });
      const { user, unmount } = setup({ onSubmit });
      await user.type(screen.getByLabelText("Passkey"), "pk-12345");
      await user.click(screen.getByRole("button", { name: "Unlock" }));
      const alert = await screen.findByRole("alert");
      expect(alert).toHaveTextContent(text);
      expect(alert.textContent).not.toContain("{");
      unmount();
    }
  });

  it("14 Cancel and Esc call onCancel; reopening starts clean", async () => {
    const onSubmit = vi.fn(async () => {
      throw new ApiError(
        401,
        "invalid_credentials",
        "Incorrect passkey (3 attempts left)",
      );
    });
    const { props, user, rerender } = setup({ onSubmit });
    expect(screen.getByLabelText("Passkey")).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(props.onCancel).toHaveBeenCalledTimes(1);
    await user.keyboard("{Escape}");
    expect(props.onCancel).toHaveBeenCalledTimes(2);
    await user.type(screen.getByLabelText("Passkey"), "pk-12345");
    await user.click(screen.getByRole("button", { name: "Unlock" }));
    await screen.findByRole("alert");
    rerender(<PasskeyDialog {...props} open={false} />);
    rerender(<PasskeyDialog {...props} open />);
    expect(screen.getByLabelText("Passkey")).toHaveValue("");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByLabelText("Passkey")).toHaveFocus();
  });

  it("15 closing returns focus to the account menu trigger", async () => {
    const trigger = document.createElement("button");
    trigger.setAttribute("data-account-menu-trigger", "");
    document.body.appendChild(trigger);
    try {
      const { props, rerender } = setup();
      rerender(<PasskeyDialog {...props} open={false} />);
      await vi.waitFor(() => expect(trigger).toHaveFocus());
    } finally {
      trigger.remove();
    }
  });
});
