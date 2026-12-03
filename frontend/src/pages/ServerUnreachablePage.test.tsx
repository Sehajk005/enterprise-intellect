import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { SERVER_UNREACHABLE_MESSAGE } from "@/api/errors";
import { ServerUnreachablePage } from "./ServerUnreachablePage";

describe("ServerUnreachablePage", () => {
  it("21 Reload button calls onReload once", async () => {
    const onReload = vi.fn();
    render(<ServerUnreachablePage onReload={onReload} />);
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      SERVER_UNREACHABLE_MESSAGE,
    );
    await userEvent
      .setup()
      .click(screen.getByRole("button", { name: "Reload" }));
    expect(onReload).toHaveBeenCalledTimes(1);
  });
});
