import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import { chatSummary, docFor, renderMyDocs } from "@/test/myDocsShell";

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({
      matches: false,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
});

type Req = { mock: { calls: unknown[][] } };
const generatePosts = (request: Req) =>
  request.mock.calls.filter(([p]) =>
    /\/(summary|key-points)$/.test(p as string),
  );
const panel = () => screen.findByRole("complementary", { name: "Document" });

function world(opts: { doc: () => unknown; summaryReply?: unknown }) {
  return (path: string, init?: { method?: string }) => {
    const method = init?.method ?? "GET";
    if (path === "/chats?mode=upload") {
      return [{ ...chatSummary("c1", "ready"), document_id: "d-c1" }];
    }
    if (path === "/chats/c1") {
      return {
        ...chatSummary("c1", "ready"),
        document_id: "d-c1",
        messages: [],
      };
    }
    if (path === "/documents/d-c1" && method === "GET") return opts.doc();
    if (path === "/documents/d-c1/summary" && method === "POST") {
      return opts.summaryReply;
    }
    return [];
  };
}

describe("document results on reopen", () => {
  it("14 AC-4.4-03 / NFR-4.4-01 cached results show on reopen (server cache)", async () => {
    const a = renderMyDocs(
      world({
        doc: () => ({
          ...docFor("d-c1", "ready"),
          summary: {
            summary: "## Cached",
            cached: true,
            prompt_version: "summary-v1",
          },
          key_points: {
            points: [{ point: "Due 30 Sep", page: 2, section: null }],
            cached: true,
            prompt_version: "keypoints-v1",
          },
        }),
      }),
      "/documents/c1",
    );
    const p = await panel();
    expect(
      await within(p).findByRole("heading", { name: "Cached" }),
    ).toBeVisible();
    expect(within(p).getByRole("tab", { name: "Summary" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    within(p).getByRole("tab", { name: "Summary" }).focus();
    await a.user.keyboard("{ArrowRight}");
    expect(await within(p).findByText("Due 30 Sep")).toBeVisible();
    expect(p.querySelector("[data-chip]")).toHaveTextContent("p. 2");
    expect(generatePosts(a.request)).toHaveLength(0);
  });

  it("15 AC-4.4-03 cached results show instantly on reopen (same session)", async () => {
    let hang = false;
    const a = renderMyDocs(
      world({
        doc: () =>
          hang ? new Promise(() => undefined) : docFor("d-c1", "ready"),
        summaryReply: {
          summary: "Session summary text",
          cached: false,
          prompt_version: "summary-v1",
        },
      }),
      "/documents/c1",
    );
    const p = await panel();
    await within(p).findByText("Ready");
    await a.user.click(
      within(p).getByRole("button", { name: "Generate Summary" }),
    );
    await within(p).findByText("Session summary text");
    const mode = within(screen.getByRole("group", { name: "Mode" }));
    await a.user.click(mode.getByRole("link", { name: "Knowledge" }));
    hang = true;
    await a.user.click(mode.getByRole("link", { name: "My Docs" }));
    const region = await screen.findByRole("region", {
      name: "My Documents chats",
    });
    await a.user.click(
      await within(region).findByRole("link", { name: /New chat/ }),
    );
    await screen.findByRole("textbox", { name: "Message" });
    expect(screen.getByText("Session summary text")).toBeVisible();
    await waitFor(() =>
      expect(
        a.request.mock.calls.filter(([x]) => x === "/documents/d-c1/summary"),
      ).toHaveLength(1),
    );
  });
});
