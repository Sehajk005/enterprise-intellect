import { describe, expect, it } from "vitest";
import { ApiError, GENERIC_ERROR_MESSAGE } from "../api/errors";
import {
  EXPIRY_OPTIONS,
  INVITE_DEFAULT_DAYS,
  expiryLabel,
  inviteErrorMessage,
} from "./invites";

describe("invites helpers", () => {
  it("1 FR-1.7-06 expiry options are 1 to 30 days with 7 as the default", () => {
    expect(EXPIRY_OPTIONS).toHaveLength(30);
    expect(EXPIRY_OPTIONS[0]).toBe(1);
    expect(EXPIRY_OPTIONS[29]).toBe(30);
    for (let i = 1; i < EXPIRY_OPTIONS.length; i++) {
      expect(EXPIRY_OPTIONS[i]).toBeGreaterThan(EXPIRY_OPTIONS[i - 1]);
    }
    expect(INVITE_DEFAULT_DAYS).toBe(7);
    expect(expiryLabel(1)).toBe("1 day");
    expect(expiryLabel(7)).toBe("7 days");
    expect(expiryLabel(30)).toBe("30 days");
  });

  it("2 Error row: inviteErrorMessage returns the server message, null for admin_session_required, never raw JSON", () => {
    expect(
      inviteErrorMessage(
        new ApiError(
          422,
          "validation_error",
          "Some fields are missing or invalid.",
        ),
      ),
    ).toBe("Some fields are missing or invalid.");
    expect(
      inviteErrorMessage(
        new ApiError(403, "forbidden", "You don't have access to this."),
      ),
    ).toBe("You don't have access to this.");
    expect(
      inviteErrorMessage(
        new ApiError(
          403,
          "admin_session_required",
          "Unlock Admin Mode to continue.",
        ),
      ),
    ).toBeNull();
    expect(
      inviteErrorMessage(
        new ApiError(0, "network_error", "Can't reach the server."),
      ),
    ).toBe("Can't reach the server.");
    expect(inviteErrorMessage(new Error('{"error":1}'))).toBe(
      GENERIC_ERROR_MESSAGE,
    );
    expect(inviteErrorMessage("boom")).toBe(GENERIC_ERROR_MESSAGE);
  });
});
