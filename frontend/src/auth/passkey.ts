import { GENERIC_ERROR_MESSAGE, isApiError } from "../api/errors";
import type { FieldErrors } from "./validation";

export const PASSKEY_MIN_LENGTH = 8; // App Flows §6, backend PASSKEY_MIN_LENGTH
export const PASSKEY_REQUIRED_MESSAGE = "Enter your passkey";
export const PASSKEY_TOO_SHORT_MESSAGE =
  "Passkey must be at least 8 characters";
export const PASSKEY_CONFIRM_REQUIRED_MESSAGE = "Confirm your passkey";
export const PASSKEYS_DIFFER_MESSAGE = "Passkeys do not match";
export const PASSKEY_HINT = "At least 8 characters";

export type PasskeyMode = "set" | "unlock";
export type PasskeyField = "passkey" | "confirm";

export function validatePasskey(
  mode: PasskeyMode,
  v: { passkey: string; confirm: string },
): FieldErrors<PasskeyField> {
  const errors: FieldErrors<PasskeyField> = {};
  if (v.passkey === "") errors.passkey = PASSKEY_REQUIRED_MESSAGE;
  else if (v.passkey.length < PASSKEY_MIN_LENGTH)
    errors.passkey = PASSKEY_TOO_SHORT_MESSAGE;
  if (mode === "set") {
    if (v.confirm === "") errors.confirm = PASSKEY_CONFIRM_REQUIRED_MESSAGE;
    else if (v.confirm !== v.passkey) errors.confirm = PASSKEYS_DIFFER_MESSAGE;
  }
  return errors;
}

export function minutesLeft(remainingMs: number): number {
  return Math.max(0, Math.floor(remainingMs / 60_000));
}

export function countdownLabel(minutes: number): string {
  return minutes >= 1
    ? `Admin session · ${minutes} min left`
    : "Admin session · less than 1 min left";
}

/** Deliberately not authErrorMessage: that maps invalid_credentials to the login text. */
export function passkeyErrorMessage(e: unknown): string {
  return isApiError(e) ? e.message : GENERIC_ERROR_MESSAGE;
}
