import { GENERIC_ERROR_MESSAGE, isApiError } from "../api/errors";
import type { SignupIn } from "../api/types";

export const PASSWORD_MIN_LENGTH = 10;

// App Flows §2
export const LOGIN_FAILED_MESSAGE = "Email or password is incorrect";
export const INVITE_INVALID_MESSAGE =
  "This invite code is invalid or has expired";
export const EMAIL_TAKEN_MESSAGE = "An account with this email already exists";
export const ACCOUNT_CREATED_MESSAGE = "Account created, please log in.";

// Field messages
export const INVITE_REQUIRED_MESSAGE = "Enter your invite code";
export const EMAIL_REQUIRED_MESSAGE = "Enter your email";
export const EMAIL_INVALID_MESSAGE = "Enter a valid email address";
export const PASSWORD_REQUIRED_MESSAGE = "Enter your password"; // pragma: allowlist secret
export const PASSWORD_TOO_SHORT_MESSAGE =
  "Password must be at least 10 characters";
export const CONFIRM_REQUIRED_MESSAGE = "Confirm your password";
export const PASSWORDS_DIFFER_MESSAGE = "Passwords do not match"; // pragma: allowlist secret
export const PASSWORD_HINT = "At least 10 characters"; // pragma: allowlist secret

export type LoginField = "email" | "password";
export type SignupField =
  "invite_code" | "email" | "password" | "password_confirm";
export type FieldErrors<F extends string> = Partial<Record<F, string>>;

/** Same shape rule as the server: one "@", non-empty parts, no whitespace, at most 320 chars. */
export function isEmailShaped(email: string): boolean {
  const value = email.trim();
  if (value.length === 0 || value.length > 320 || /\s/.test(value))
    return false;
  const parts = value.split("@");
  return parts.length === 2 && parts[0]!.length > 0 && parts[1]!.length > 0;
}

function emailError(email: string): string | undefined {
  if (email.trim() === "") return EMAIL_REQUIRED_MESSAGE;
  if (!isEmailShaped(email)) return EMAIL_INVALID_MESSAGE;
  return undefined;
}

export function validateLogin(v: {
  email: string;
  password: string;
}): FieldErrors<LoginField> {
  const errors: FieldErrors<LoginField> = {};
  const e = emailError(v.email);
  if (e) errors.email = e;
  if (v.password === "") errors.password = PASSWORD_REQUIRED_MESSAGE;
  return errors;
}

export function validateSignup(v: SignupIn): FieldErrors<SignupField> {
  const errors: FieldErrors<SignupField> = {};
  if (v.invite_code.trim() === "") errors.invite_code = INVITE_REQUIRED_MESSAGE;
  const e = emailError(v.email);
  if (e) errors.email = e;
  if (v.password === "") errors.password = PASSWORD_REQUIRED_MESSAGE;
  else if (v.password.length < PASSWORD_MIN_LENGTH)
    errors.password = PASSWORD_TOO_SHORT_MESSAGE;
  if (v.password_confirm === "")
    errors.password_confirm = CONFIRM_REQUIRED_MESSAGE;
  else if (v.password_confirm !== v.password)
    errors.password_confirm = PASSWORDS_DIFFER_MESSAGE;
  return errors;
}

export function authErrorMessage(e: unknown): string {
  if (!isApiError(e)) return GENERIC_ERROR_MESSAGE;
  switch (e.code) {
    case "invalid_credentials":
      return LOGIN_FAILED_MESSAGE;
    case "invite_invalid":
      return INVITE_INVALID_MESSAGE;
    case "email_taken":
      return EMAIL_TAKEN_MESSAGE;
    default:
      return e.message;
  }
}

/** Maps a 422 `body.<name>` path to the page's own text for that field. */
export function serverFieldErrors<F extends string>(
  e: unknown,
  messages: Record<F, string>,
): FieldErrors<F> {
  const out: FieldErrors<F> = {};
  if (!isApiError(e) || e.status !== 422 || e.code !== "validation_error")
    return out;
  const fields = e.details["fields"];
  if (!Array.isArray(fields)) return out;
  for (const item of fields) {
    if (typeof item !== "object" || item === null) continue;
    const path = (item as { field?: unknown }).field;
    if (typeof path !== "string" || !path.startsWith("body.")) continue;
    const name = path.slice(5);
    if (Object.prototype.hasOwnProperty.call(messages, name)) {
      out[name as F] = messages[name as F];
    }
  }
  return out;
}
