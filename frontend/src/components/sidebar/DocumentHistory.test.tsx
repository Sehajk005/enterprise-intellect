import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { ApiError } from "@/api/errors";
import {
  chatSummary,
  documentOut,
  fileOf,
  path,
  renderMyDocs,
  sidebarInput,
} from "@/test/myDocsShell";

const region = () => screen.getByRole("region", { name: "My Documents chats" });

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
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("DocumentHistory", () => {
  it("5 FR-4.4-01 lists document chats with status dots", async () => {
    const chats = [
      chatSummary("a", "pending", "Alpha"),
      chatSummary("b", "processing", "Bravo"),
      chatSummary("c", "ready", "Charlie"),
      chatSummary("d", "failed", "Delta"),
      chatSummary("e", null, "Echo"),
    ];
    renderMyDocs((p) => (p === "/chats?mode=upload" ? chats : []));
    const words = [
      "Pending",
      "Processing",
      "Ready",
      "Failed",
      "Document deleted",
    ];
    const status = ["pending", "processing", "ready", "failed", "deleted"];
    const links = await within(region()).findAllByRole("link");
    expect(links).toHaveLength(5);
    links.forEach((link, i) => {
      expect(link).toHaveAttribute("href", `/documents/${chats[i].id}`);
      expect(link).toHaveTextContent(chats[i].title);
      expect(link).toHaveTextContent(words[i]);
      const dot = link.querySelector("[data-status]") as HTMLElement;
      expect(dot).toHaveAttribute("data-status", status[i]);
      expect(dot).toHaveAttribute("title", words[i]);
    });
    expect(links[1].querySelector("[data-status] span")?.className).toContain(
      "animate-pulse",
    );
  });

  it("6 active row", async () => {
    renderMyDocs(
      (p) =>
        p === "/chats?mode=upload"
          ? [
              chatSummary("a", "ready", "Alpha"),
              chatSummary("b", "ready", "Bravo"),
            ]
          : { ...chatSummary("b", "ready"), messages: [] },
      "/documents/b",
    );
    const links = await within(region()).findAllByRole("link");
    expect(links[1]).toHaveAttribute("aria-current", "page");
    expect(links[0]).not.toHaveAttribute("aria-current");
  });

  it("7 loading and error", async () => {
    let fail: (e: unknown) => void = () => {};
    renderMyDocs((p) => {
      if (p !== "/chats?mode=upload") return [];
      return new Promise((_res, rej) => {
        fail = rej;
      });
    });
    expect(region().querySelectorAll("[data-skeleton-row]")).toHaveLength(5);
    expect(within(region()).getByText("Loading chats…")).toHaveClass("sr-only");
    await act(async () =>
      fail(new ApiError(500, "internal_error", "Server broke.")),
    );
    expect(await within(region()).findByRole("alert")).toHaveTextContent(
      "Server broke.",
    );
  });

  it("7b error then Try again", async () => {
    let n = 0;
    const { user, request } = renderMyDocs((p) => {
      if (p !== "/chats?mode=upload") return [];
      n += 1;
      if (n === 1) throw new ApiError(500, "internal_error", "Server broke.");
      return [chatSummary("a", "ready", "Alpha")];
    });
    const alert = await within(region()).findByRole("alert");
    expect(alert).toHaveTextContent("Server broke.");
    await user.click(
      within(region()).getByRole("button", { name: "Try again" }),
    );
    expect(await within(region()).findByRole("link")).toBeInTheDocument();
    expect(
      request.mock.calls.filter(([p]) => p === "/chats?mode=upload"),
    ).toHaveLength(2);
  });

  it("8 empty list", async () => {
    renderMyDocs(() => []);
    expect(
      await within(region()).findByText("No chats yet"),
    ).toBeInTheDocument();
  });

  it("9 NFR-4.4-02 polling stops once settled", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let n = 0;
    const { listGets } = renderMyDocs((p) => {
      if (p !== "/chats?mode=upload") return [];
      n += 1;
      return [chatSummary("a", n === 1 ? "pending" : "ready", "Alpha")];
    });
    await within(region()).findByText("Pending");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    await within(region()).findByText("Ready");
    expect(listGets()).toBe(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4100);
    });
    expect(listGets()).toBe(2);
  });

  it("9b a failed refresh stops polling", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let n = 0;
    const { listGets } = renderMyDocs((p) => {
      if (p !== "/chats?mode=upload") return [];
      n += 1;
      if (n === 1) return [chatSummary("a", "pending", "Alpha")];
      throw new ApiError(500, "internal_error", "Server broke.");
    });
    await within(region()).findByText("Pending");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100);
    });
    expect(listGets()).toBe(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(4100);
    });
    expect(listGets()).toBe(2);
  });

  it("10 Edge sidebar polling stops when leaving My Documents", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { listGets } = renderMyDocs((p) =>
      p === "/chats?mode=upload" ? [chatSummary("a", "pending", "Alpha")] : [],
    );
    await within(region()).findByText("Pending");
    fireEvent.click(screen.getByRole("link", { name: "Knowledge" }));
    const before = listGets();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6100);
    });
    expect(listGets()).toBe(before);
  });

  it("21 Edge upload while another is processing proceeds", async () => {
    let uploaded = false;
    const { user, posts } = renderMyDocs((p, init) => {
      if (p === "/documents" && init?.method === "POST") {
        uploaded = true;
        return documentOut("B");
      }
      if (p === "/chats?mode=upload")
        return uploaded
          ? [
              chatSummary("B", "pending", "Bee"),
              chatSummary("A", "processing", "Ay"),
            ]
          : [chatSummary("A", "processing", "Ay")];
      return [];
    });
    await within(region()).findByText("Processing");
    await user.upload(sidebarInput(), fileOf("Policy.pdf"));
    await waitFor(() => expect(path()).toBe("/documents/B"));
    expect(posts()).toHaveLength(1);
    await waitFor(() =>
      expect(within(region()).getAllByRole("link")).toHaveLength(2),
    );
  });
});
