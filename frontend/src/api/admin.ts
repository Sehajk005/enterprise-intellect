import { apiClient, type ApiClient } from "./client";
import type { AdminTokenOut, InviteIn, InviteOut, PasskeyIn } from "./types";

/** Creates a one-time invite code (returned once, never readable again). */
export function createInvite(
  expiresInDays: number,
  client: ApiClient = apiClient,
): Promise<InviteOut> {
  return client.request<InviteOut>("/admin/invites", {
    method: "POST",
    json: { expires_in_days: expiresInDays } satisfies InviteIn,
  });
}

/** Sets the admin passkey for the first time (201, empty body). */
export function setPasskey(
  passkey: string,
  client: ApiClient = apiClient,
): Promise<void> {
  return client.request<void>("/admin/passkey", {
    method: "POST",
    json: { passkey } satisfies PasskeyIn,
  });
}

/** Unlocks Admin Mode: returns the elevated token and its lifetime in seconds. */
export function unlockAdmin(
  passkey: string,
  client: ApiClient = apiClient,
): Promise<AdminTokenOut> {
  return client.request<AdminTokenOut>("/admin/unlock", {
    method: "POST",
    json: { passkey } satisfies PasskeyIn,
  });
}
