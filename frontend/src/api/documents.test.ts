import { describe, expect, it, vi } from "vitest";
import type { ApiClient } from "./client";
import {
  deletePersonalDocument,
  generateKeyPoints,
  generateSummary,
  getPersonalDocument,
  retryPersonalDocument,
  uploadPersonalDocument,
} from "./documents";

function fake() {
  const request = vi.fn(async () => ({}));
  return { request, client: { request } as unknown as ApiClient };
}
const form = (request: ReturnType<typeof fake>["request"]) =>
  request.mock.calls[0] as unknown as [
    string,
    { method: string; formData: FormData },
  ];

describe("uploadPersonalDocument", () => {
  it("4 sends multipart POST /documents", async () => {
    const file = new File(["x"], "Policy.pdf", { type: "application/pdf" });
    const a = fake();
    await uploadPersonalDocument({ file }, a.client);
    const [path, init] = form(a.request);
    expect(path).toBe("/documents");
    expect(init.method).toBe("POST");
    expect((init.formData.get("file") as File).name).toBe("Policy.pdf");
    expect(init.formData.has("on_conflict")).toBe(false);
    expect(init.formData.has("new_filename")).toBe(false);
    expect(init.formData.has("category")).toBe(false);

    const b = fake();
    await uploadPersonalDocument({ file, onConflict: "replace" }, b.client);
    const fb = form(b.request)[1].formData;
    expect(fb.get("on_conflict")).toBe("replace");
    expect(fb.has("new_filename")).toBe(false);

    const c = fake();
    await uploadPersonalDocument(
      { file, onConflict: "keep_both", newFilename: "Notes (2).pdf" },
      c.client,
    );
    const fc = form(c.request)[1].formData;
    expect(fc.get("on_conflict")).toBe("keep_both");
    expect(fc.get("new_filename")).toBe("Notes (2).pdf");
  });
});

describe("personal document routes", () => {
  it("5 get/retry/delete call the D1/TRD routes", async () => {
    const a = fake();
    const signal = new AbortController().signal;
    await getPersonalDocument("d 1", a.client, signal);
    expect(a.request).toHaveBeenLastCalledWith("/documents/d%201", {
      method: "GET",
      signal,
    });
    await retryPersonalDocument("d1", a.client);
    expect(a.request).toHaveBeenLastCalledWith("/documents/d1/retry", {
      method: "POST",
    });
    await deletePersonalDocument("d1", a.client);
    expect(a.request).toHaveBeenLastCalledWith("/documents/d1", {
      method: "DELETE",
    });
  });
});

describe("generation routes", () => {
  it("3 generateSummary / generateKeyPoints call the TRD routes", async () => {
    const a = fake();
    await generateSummary("d 1", false, a.client);
    expect(a.request).toHaveBeenLastCalledWith("/documents/d%201/summary", {
      method: "POST",
      json: { regenerate: false },
    });
    await generateKeyPoints("d1", true, a.client);
    expect(a.request).toHaveBeenLastCalledWith("/documents/d1/key-points", {
      method: "POST",
      json: { regenerate: true },
    });
  });
});
