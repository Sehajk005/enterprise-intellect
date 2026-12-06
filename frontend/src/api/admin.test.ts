import { describe, expect, it, vi } from "vitest";
import { createFakeLocks } from "../test/fakeLocks";
import { createTokenStore } from "../auth/tokenStore";
import { createRefresher } from "../auth/refresh";
import { createApiClient } from "./client";
import {
  createInvite,
  deleteAdminDocument,
  listAdminDocuments,
  retryAdminDocument,
  setPasskey,
  unlockAdmin,
  uploadAdminDocument,
} from "./admin";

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

  it("FR-2.5-01 listAdminDocuments builds the query string and GETs with the admin token", async () => {
    const body = { items: [], total: 0, page: 1, page_size: 20 };
    const s = setup(() => new Response(JSON.stringify(body), { status: 200 }));
    s.store.setAdminToken("ADM1");
    await expect(listAdminDocuments({ page: 1 }, s.client)).resolves.toEqual(
      body,
    );
    expect(s.calls[0].url).toBe("/api/v1/admin/documents?page=1&page_size=20");
    expect(s.calls[0].init.method).toBe("GET");
    const h = new Headers(s.calls[0].init.headers);
    expect(h.get("X-Admin-Token")).toBe("ADM1");
    await expect(
      listAdminDocuments(
        { q: "  a&b  ", category: "HR", status: "failed", page: 2 },
        s.client,
      ),
    ).resolves.toEqual(body);
    expect(s.calls[1].url).toBe(
      "/api/v1/admin/documents?q=a%26b&category=HR&status=failed&page=2&page_size=20",
    );
    await listAdminDocuments({ q: "   ", page: 1 }, s.client);
    expect(s.calls[2].url).toBe("/api/v1/admin/documents?page=1&page_size=20");
  });

  it("A2 FR-2.5-03 uploadAdminDocument posts multipart file, category and optional effective_date", async () => {
    const out = {
      id: "d1",
      filename: "HR_Leave_Policy.pdf",
      status: "pending",
    };
    const s = setup(() => new Response(JSON.stringify(out), { status: 202 }));
    s.store.setAdminToken("ADM1");
    const file = new File(["%PDF-1.4"], "HR_Leave_Policy.pdf", {
      type: "application/pdf",
    });
    await expect(
      uploadAdminDocument(
        { file, category: "HR", effectiveDate: "2026-12-01" },
        s.client,
      ),
    ).resolves.toEqual(out);
    await expect(
      uploadAdminDocument({ file, category: "IT" }, s.client),
    ).resolves.toEqual(out);
    await expect(
      uploadAdminDocument(
        { file, category: "IT", effectiveDate: "" },
        s.client,
      ),
    ).resolves.toEqual(out);
    expect(s.calls).toHaveLength(3);
    for (const c of s.calls) {
      expect(c.url).toBe("/api/v1/admin/documents");
      expect(c.init.method).toBe("POST");
      const h = new Headers(c.init.headers);
      expect(h.get("X-Admin-Token")).toBe("ADM1");
      expect(h.get("Content-Type")).toBeNull();
      expect(c.init.body).toBeInstanceOf(FormData);
      const fd = c.init.body as FormData;
      expect(fd.has("on_conflict")).toBe(false);
      expect(fd.has("new_filename")).toBe(false);
    }
    const fd1 = s.calls[0].init.body as FormData;
    expect((fd1.get("file") as File).name).toBe("HR_Leave_Policy.pdf");
    expect(fd1.get("category")).toBe("HR");
    expect(fd1.get("effective_date")).toBe("2026-12-01");
    expect((s.calls[1].init.body as FormData).has("effective_date")).toBe(
      false,
    );
    expect((s.calls[2].init.body as FormData).has("effective_date")).toBe(
      false,
    );
  });

  it("A3 FR-2.5-04 / AC-2.5-03 uploadAdminDocument sends on_conflict and new_filename", async () => {
    const out = { id: "d1", filename: "Policy.pdf", status: "pending" };
    const s = setup(() => new Response(JSON.stringify(out), { status: 202 }));
    s.store.setAdminToken("ADM1");
    const file = new File(["%PDF-1.4"], "Policy.pdf", {
      type: "application/pdf",
    });
    const base = { file, category: "HR" as const, effectiveDate: "2026-12-01" };
    await uploadAdminDocument({ ...base, onConflict: "replace" }, s.client);
    await uploadAdminDocument(
      { ...base, onConflict: "keep_both", newFilename: "Policy (2).pdf" },
      s.client,
    );
    await uploadAdminDocument(
      { ...base, onConflict: "replace", newFilename: "ignored.pdf" },
      s.client,
    );
    expect(s.calls).toHaveLength(3);
    const fds = s.calls.map((c) => c.init.body as FormData);
    expect(fds[0].get("on_conflict")).toBe("replace");
    expect(fds[0].has("new_filename")).toBe(false);
    expect(fds[1].get("on_conflict")).toBe("keep_both");
    expect(fds[1].get("new_filename")).toBe("Policy (2).pdf");
    expect(fds[2].has("new_filename")).toBe(false);
    for (const c of s.calls) {
      const fd = c.init.body as FormData;
      expect((fd.get("file") as File).name).toBe("Policy.pdf");
      expect(fd.get("category")).toBe("HR");
      expect(fd.get("effective_date")).toBe("2026-12-01");
      expect(new Headers(c.init.headers).get("Content-Type")).toBeNull();
    }
  });

  it("A4 FR-2.5-05 retryAdminDocument POSTs the retry route", async () => {
    const out = { id: "d-1", filename: "a.pdf", status: "pending" };
    const s = setup(() => new Response(JSON.stringify(out), { status: 202 }));
    s.store.setAdminToken("ADM1");
    await expect(retryAdminDocument("d-1", s.client)).resolves.toEqual(out);
    expect(s.calls).toHaveLength(1);
    expect(s.calls[0].url).toBe("/api/v1/admin/documents/d-1/retry");
    expect(s.calls[0].init.method).toBe("POST");
    expect(s.calls[0].init.body ?? null).toBeNull();
    const h = new Headers(s.calls[0].init.headers);
    expect(h.get("X-Admin-Token")).toBe("ADM1");
    expect(h.get("Authorization")).toBe("Bearer A1");
  });

  it("A5 FR-2.5-05 deleteAdminDocument sends DELETE and resolves on 204", async () => {
    const s = setup(() => new Response(null, { status: 204 }));
    s.store.setAdminToken("ADM1");
    await expect(deleteAdminDocument("d-1", s.client)).resolves.toBeUndefined();
    expect(s.calls[0].url).toBe("/api/v1/admin/documents/d-1");
    expect(s.calls[0].init.method).toBe("DELETE");
    expect(s.calls[0].init.body ?? null).toBeNull();
    expect(new Headers(s.calls[0].init.headers).get("X-Admin-Token")).toBe(
      "ADM1",
    );
  });

  it("A6 FR-2.5-05 Replace sends the file under the row's name", async () => {
    const out = {
      id: "d2",
      filename: "HR_Leave_Policy.pdf",
      status: "pending",
    };
    const s = setup(() => new Response(JSON.stringify(out), { status: 202 }));
    s.store.setAdminToken("ADM1");
    const file = new File(["%PDF-1.4"], "new-draft.pdf", {
      type: "application/pdf",
    });
    await uploadAdminDocument(
      {
        file,
        category: "HR",
        onConflict: "replace",
        filename: "HR_Leave_Policy.pdf",
      },
      s.client,
    );
    const fd = s.calls[0].init.body as FormData;
    expect((fd.get("file") as File).name).toBe("HR_Leave_Policy.pdf");
    expect(fd.get("on_conflict")).toBe("replace");
    expect(fd.has("new_filename")).toBe(false);
  });
});
