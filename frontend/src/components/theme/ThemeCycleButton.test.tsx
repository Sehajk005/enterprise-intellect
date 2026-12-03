import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderWithProviders } from "@/test/render";
import { AuthCard } from "@/components/auth/AuthCard";

beforeEach(() => {
  localStorage.clear();
  document.documentElement.classList.remove("dark");
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
});
afterEach(() => vi.unstubAllGlobals());

describe("ThemeCycleButton", () => {
  it("10 login page theme button cycles Light, Dark, System (UI spec 6.1)", async () => {
    const user = userEvent.setup();
    renderWithProviders(<AuthCard>content</AuthCard>);
    const btn = () => screen.getByRole("button", { name: /^Theme: / });
    expect(btn()).toHaveAccessibleName("Theme: System");
    await user.click(btn());
    expect(btn()).toHaveAccessibleName("Theme: Light");
    await user.click(btn());
    expect(btn()).toHaveAccessibleName("Theme: Dark");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    await user.click(btn());
    expect(btn()).toHaveAccessibleName("Theme: System");
    expect(btn()).toHaveAttribute("title", "Theme: System");
    expect(Object.keys(localStorage)).toEqual(["theme"]);
  });
});
