import { describe, expect, it, vi } from "vitest";
import { createFakeLocks } from "../test/fakeLocks";
import { createTokenStore } from "../auth/tokenStore";
import { createRefresher } from "../auth/refresh";
import { createApiClient } from "./client";
import { createInvite, setPasskey, unlockAdmin } from "./admin";

function setup(response: () => Response) {
  const store = createTokenStore();
  store.setAccessToken("A1");
  const calls: { url: string; init: RequestInit }[] = [];
  const fetchImpl = vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ url, init });
    return response();
  }) as unknown as typeof fetch;
  const refresher = createRefresher({
    fetchImpl,
    locks: createFakeLocks(),
    store,
  });
  return {
    client: createApiClient({ fetchImpl, store, refresher }),
    calls,
    store,
  };
}

describe("admin api", () => {
  it("4 setPasskey posts the passkey and resolves on 201", async () => {
    const s = setup(() => new Response(null, { status: 201 }));
    await expect(setPasskey("pk-12345", s.client)).resolves.toBeUndefined();
    expect(s.calls).toHaveLength(1);
    expect(s.calls[0].url).toBe("/api/v1/admin/passkey");
    expect(s.calls[0].init.method).toBe("POST");
    const h = new Headers(s.calls[0].init.headers);
    expect(h.get("Content-Type")).toBe("application/json");
    expect(h.get("Authorization")).toBe("Bearer A1");
    expect(s.calls[0].init.body).toBe('{"passkey":"pk-12345"}');
  });

  it("5 unlockAdmin posts the passkey and returns the admin token", async () => {
    const s = setup(
      () =>
        new Response(JSON.stringify({ admin_token: "ADM1", expires_in: 900 }), {
          status: 200,
        }),
    );
    await expect(unlockAdmin("pk-12345", s.client)).resolves.toEqual({
      admin_token: "ADM1",
      expires_in: 900,
    });
    expect(s.calls[0].url).toBe("/api/v1/admin/unlock");
    expect(s.calls[0].init.method).toBe("POST");
    expect(s.calls[0].init.body).toBe('{"passkey":"pk-12345"}');
  });

  it("3 FR-1.7-06 createInvite posts expires_in_days with both tokens and returns the code", async () => {
    const out = {
      code: "ABCD-EFGH-JKMN-PQRS-TVWX-YZ01-23", // pragma: allowlist secret
      expires_at: "2026-12-10T12:00:00Z",
    };
    const s = setup(() => new Response(JSON.stringify(out), { status: 201 }));
    s.store.setAdminToken("ADM1");
    await expect(createInvite(14, s.client)).resolves.toEqual(out);
    expect(s.calls).toHaveLength(1);
    expect(s.calls[0].url).toBe("/api/v1/admin/invites");
    expect(s.calls[0].init.method).toBe("POST");
    const h = new Headers(s.calls[0].init.headers);
    expect(h.get("Content-Type")).toBe("application/json");
    expect(h.get("Authorization")).toBe("Bearer A1");
    expect(h.get("X-Admin-Token")).toBe("ADM1");
    expect(s.calls[0].init.body).toBe('{"expires_in_days":14}');
  });
});
