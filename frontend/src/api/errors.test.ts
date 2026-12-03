import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, GENERIC_ERROR_MESSAGE, parseApiError } from "./errors";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("parseApiError", () => {
  it("reads the TRD §9 shape", async () => {
    const res = new Response(
      JSON.stringify({
        error: {
          code: "duplicate_name",
          message: "A file with this name already exists.",
          request_id: "r1",
          details: { x: 1 },
        },
      }),
      { status: 409 },
    );
    const err = await parseApiError(res);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(409);
    expect(err.code).toBe("duplicate_name");
    expect(err.message).toBe("A file with this name already exists.");
    expect(err.requestId).toBe("r1");
    expect(err.details).toEqual({ x: 1 });
  });

  it("Any other API error: unshaped HTML body never reaches message (error row 4)", async () => {
    const res = new Response("<html>Bad Gateway</html>", {
      status: 502,
      headers: { "X-Request-ID": "r2" },
    });
    const err = await parseApiError(res);
    expect(err.code).toBe("http_error");
    expect(err.message).toBe(GENERIC_ERROR_MESSAGE);
    expect(err.requestId).toBe("r2");
    expect(err.message).not.toContain("<html>");
  });

  it("Any other API error: JSON that is not the error shape gives the generic message", async () => {
    const res = new Response(JSON.stringify({ detail: "boom" }), {
      status: 400,
    });
    const err = await parseApiError(res);
    expect(err.message).toBe(GENERIC_ERROR_MESSAGE);
    expect(err.message).not.toContain("{");
    expect(err.message).not.toContain("boom");
  });
});
