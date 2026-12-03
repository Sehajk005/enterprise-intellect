import { apiClient, type ApiClient } from "./client";
import type { LoginIn, SignupIn, SignupOut, TokenOut } from "./types";

/** No Authorization header and no refresh on 401 (`auth: false`). */
export function login(
  body: LoginIn,
  client: ApiClient = apiClient,
): Promise<TokenOut> {
  return client.request<TokenOut>("/auth/login", {
    method: "POST",
    json: body,
    auth: false,
  });
}

export function signup(
  body: SignupIn,
  client: ApiClient = apiClient,
): Promise<SignupOut> {
  return client.request<SignupOut>("/auth/signup", {
    method: "POST",
    json: body,
    auth: false,
  });
}

/** Revokes the refresh cookie on the server (204). */
export function logout(
  client: ApiClient = apiClient,
  signal?: AbortSignal,
): Promise<void> {
  return client.request<void>("/auth/logout", { method: "POST", signal });
}
