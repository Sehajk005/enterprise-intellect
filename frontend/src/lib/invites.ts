import { GENERIC_ERROR_MESSAGE, isApiError } from "@/api/errors";

export const INVITE_MIN_DAYS = 1;
export const INVITE_MAX_DAYS = 30;
/** App Flows §6; matches the backend INVITE_TTL_DAYS default. */
export const INVITE_DEFAULT_DAYS = 7;
export const EXPIRY_OPTIONS: readonly number[] = Array.from(
  { length: INVITE_MAX_DAYS - INVITE_MIN_DAYS + 1 },
  (_, i) => INVITE_MIN_DAYS + i,
);
export const INVITE_ONCE_NOTE = "This code won't be shown again.";
export const COPY_FAILED_MESSAGE =
  "Couldn't copy. Select the code and copy it.";
export const INVITE_GENERATED_STATUS = "Invite code generated.";

export function expiryLabel(days: number): string {
  return days === 1 ? "1 day" : `${days} days`;
}

/** The sentence to show for a failed Generate. null: show nothing (the passkey dialog handles it). */
export function inviteErrorMessage(e: unknown): string | null {
  if (isApiError(e)) {
    if (e.status === 403 && e.code === "admin_session_required") return null;
    return e.message;
  }
  return GENERIC_ERROR_MESSAGE;
}
