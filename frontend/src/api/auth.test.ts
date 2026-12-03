import { describe, expect, it, vi } from "vitest";
import { createTokenStore } from "../auth/tokenStore";
import { createApiClient } from "./client";
import { ApiError } from "./errors";
import { login, signup } from "./auth";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status });
const errBody = (code: string) => ({
  error: { code, message: "m", request_id: "r", details: {} },
});

function setup(responses: Response[]) {
  const calls: { url: string; init: RequestInit }[] = [];
  const queue = [...responses];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ url, init });
    return queue.shift()!;
  }) as unknown as typeof fetch;
  const store = createTokenStore();
  store.setAccessToken("OLD");
  const refresher = { refresh: vi.fn().mockResolvedValue("NEW") };
  const client = createApiClient({ fetchImpl, store, refresher });
  return { calls, store, refresher, client };
}

describe("api/auth", () => {
  it("login posts JSON with no Authorization and never refreshes on 401 (NFR-1.7-01)", async () => {
    const { calls, store, refresher, client } = setup([
      json(200, { access_token: "T1", expires_in: 900 }),
      json(401, errBody("invalid_credentials")),
    ]);
    const body = { email: "a@b.test", password: "pw" }; // pragma: allowlist secret
    await expect(login(body, client)).resolves.toEqual({
      access_token: "T1",
      expires_in: 900,
    });
    await expect(login(body, client)).rejects.toMatchObject({
      code: "invalid_credentials",
    });
    expect(calls[0]!.url).toBe("/api/v1/auth/login");
    expect(calls[0]!.init.method).toBe("POST");
    const headers = new Headers(calls[0]!.init.headers);
    expect(headers.get("Content-Type")).toBe("application/json");
    expect(headers.has("Authorization")).toBe(false);
    expect(calls[0]!.init.body).toBe('{"email":"a@b.test","password":"pw"}'); // pragma: allowlist secret
    expect(refresher.refresh).toHaveBeenCalledTimes(0);
    expect(store.getAccessToken()).toBe("OLD");
  });

  it("signup posts the four fields with no Authorization and no refresh", async () => {
    const { calls, refresher, client } = setup([
      json(201, { id: "u2", email: "new@x.test", role: "user" }),
      json(400, errBody("invite_invalid")),
    ]);
    const body = {
      invite_code: "abcd-efgh",
      email: "new@x.test",
      password: "0123456789",
      password_confirm: "0123456789",
    };
    await expect(signup(body, client)).resolves.toEqual({
      id: "u2",
      email: "new@x.test",
      role: "user",
    });
    const err = await signup(body, client).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).code).toBe("invite_invalid");
    expect(calls[0]!.url).toBe("/api/v1/auth/signup");
    expect(Object.keys(JSON.parse(calls[0]!.init.body as string))).toEqual([
      "invite_code",
      "email",
      "password",
      "password_confirm",
    ]);
    expect(new Headers(calls[0]!.init.headers).has("Authorization")).toBe(
      false,
    );
    expect(refresher.refresh).toHaveBeenCalledTimes(0);
  });
});
