import { describe, expect, it } from "vitest";
import { countdownLabel, minutesLeft, validatePasskey } from "./passkey";

describe("passkey helpers", () => {
  it("1 validatePasskey set mode returns the field messages", () => {
    expect(validatePasskey("set", { passkey: "", confirm: "" })).toEqual({
      passkey: "Enter your passkey",
      confirm: "Confirm your passkey",
    });
    expect(
      validatePasskey("set", { passkey: "1234567", confirm: "1234567" }),
    ).toEqual({
      passkey: "Passkey must be at least 8 characters",
    });
    expect(
      validatePasskey("set", { passkey: "12345678", confirm: "12345679" }),
    ).toEqual({
      confirm: "Passkeys do not match",
    });
    expect(
      validatePasskey("set", { passkey: "12345678", confirm: "12345678" }),
    ).toEqual({});
  });

  it("2 validatePasskey unlock mode checks only the passkey", () => {
    expect(validatePasskey("unlock", { passkey: "", confirm: "" })).toEqual({
      passkey: "Enter your passkey",
    });
    expect(
      validatePasskey("unlock", { passkey: "1234567", confirm: "" }),
    ).toEqual({
      passkey: "Passkey must be at least 8 characters",
    });
    expect(
      validatePasskey("unlock", { passkey: "12345678", confirm: "" }),
    ).toEqual({});
  });

  it("3 Behaviour 3: countdown label shows whole minutes left", () => {
    expect(countdownLabel(minutesLeft(899_999))).toBe(
      "Admin session · 14 min left",
    );
    expect(countdownLabel(minutesLeft(840_000))).toBe(
      "Admin session · 14 min left",
    );
    expect(countdownLabel(minutesLeft(839_999))).toBe(
      "Admin session · 13 min left",
    );
    expect(countdownLabel(minutesLeft(60_000))).toBe(
      "Admin session · 1 min left",
    );
    expect(countdownLabel(minutesLeft(59_999))).toBe(
      "Admin session · less than 1 min left",
    );
    expect(countdownLabel(minutesLeft(-5))).toBe(
      "Admin session · less than 1 min left",
    );
  });
});
