import { afterEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Citation } from "@/api/types";
import { CitationList } from "./CitationList";

const PDF: Citation = {
  document_id: "d1",
  filename: "HR_Leave_Policy_v2.pdf",
  page: 4,
  section: "Annual leave",
  chunk_index: 3,
  score: 0.82,
};
const TXT: Citation = {
  document_id: "d2",
  filename: "Remote_Work_Guidelines.txt",
  page: null,
  section: "Eligibility",
  chunk_index: 0,
  score: 0.77,
};
const PDF_LABEL = "HR_Leave_Policy_v2.pdf · p. 4 · Annual leave";
const TXT_LABEL = "Remote_Work_Guidelines.txt · Eligibility";

afterEach(() => vi.restoreAllMocks());

describe("CitationList", () => {
  it("AC-3.4-03 chips show the right labels in order", () => {
    render(<CitationList citations={[PDF, TXT]} />);
    const list = screen.getByRole("list", { name: "Sources" });
    expect(list.className).toContain("flex-wrap");
    const chips = within(list).getAllByRole("button");
    expect(chips.map((c) => c.textContent)).toEqual([PDF_LABEL, TXT_LABEL]);
    expect(screen.getByRole("button", { name: PDF_LABEL })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: TXT_LABEL })).toBeInTheDocument();
    for (const c of chips) {
      expect(c.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
      expect(c.querySelector("span")?.className).toContain("truncate");
    }
  });

  it("FR-3.4-04 clicking a chip opens a popover with file, page and section; no way to open the file", async () => {
    const user = userEvent.setup();
    render(<CitationList citations={[PDF, TXT]} />);
    const chip = screen.getByRole("button", { name: PDF_LABEL });
    await user.click(chip);
    const dialog = await screen.findByRole("dialog", {
      name: "Source details",
    });
    const text = dialog.textContent ?? "";
    expect(within(dialog).getByText("File").nextSibling?.textContent).toBe(
      "HR_Leave_Policy_v2.pdf",
    );
    expect(within(dialog).getByText("Page").nextSibling?.textContent).toBe("4");
    expect(within(dialog).getByText("Section").nextSibling?.textContent).toBe(
      "Annual leave",
    );
    expect(text).toContain("HR_Leave_Policy_v2.pdf");
    expect(within(dialog).queryByRole("link")).toBeNull();
    expect(within(dialog).queryByRole("button")).toBeNull();
    expect(chip).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(chip).toHaveFocus();
  });

  it("Enter on a focused chip opens the popover", async () => {
    const user = userEvent.setup();
    render(<CitationList citations={[PDF, TXT]} />);
    await user.tab();
    expect(screen.getByRole("button", { name: PDF_LABEL })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(
      await screen.findByRole("dialog", { name: "Source details" }),
    ).toBeInTheDocument();
  });

  it("edge: TXT citation popover has no Page row", async () => {
    const user = userEvent.setup();
    render(<CitationList citations={[PDF, TXT]} />);
    await user.click(screen.getByRole("button", { name: TXT_LABEL }));
    const dialog = await screen.findByRole("dialog", {
      name: "Source details",
    });
    expect(within(dialog).getByText("File")).toBeInTheDocument();
    expect(within(dialog).getByText("Section")).toBeInTheDocument();
    expect(within(dialog).queryByText("Page")).toBeNull();
  });

  it("up to 4 chips, then +N more", async () => {
    const user = userEvent.setup();
    const six = Array.from({ length: 6 }, (_, i) => ({
      ...PDF,
      document_id: `d${i}`,
      filename: `File${i}.pdf`,
    }));
    const { unmount } = render(<CitationList citations={six} />);
    const chipNames = () =>
      within(screen.getByRole("list", { name: "Sources" }))
        .getAllByRole("button")
        .map((b) => b.textContent);
    expect(chipNames()).toHaveLength(5); // 4 chips + more
    await user.click(screen.getByRole("button", { name: "+2 more" }));
    expect(screen.queryByRole("button", { name: "+2 more" })).toBeNull();
    expect(chipNames()).toEqual(
      six.map((c) => `${c.filename} · p. 4 · Annual leave`),
    );
    unmount();
    render(<CitationList citations={six.slice(0, 4)} />);
    expect(screen.getAllByRole("button")).toHaveLength(4);
    expect(screen.queryByText(/more$/)).toBeNull();
  });

  it("EV-10 same file two pages stays in server order, DOCX uses the null-page path", () => {
    const cs: Citation[] = [
      { ...PDF, score: 0.82 },
      { ...PDF, page: 2, score: 0.79 },
      {
        document_id: "d3",
        filename: "IT_Acceptable_Use.docx",
        page: null,
        section: "Passwords",
        chunk_index: 1,
        score: 0.81,
      },
    ];
    render(<CitationList citations={cs} />);
    const names = screen.getAllByRole("button").map((b) => b.textContent);
    expect(names).toEqual([
      "HR_Leave_Policy_v2.pdf · p. 4 · Annual leave",
      "HR_Leave_Policy_v2.pdf · p. 2 · Annual leave",
      "IT_Acceptable_Use.docx · Passwords",
    ]);
    for (const n of names) {
      expect(n).not.toMatch(/null|undefined/);
    }
  });

  it("ISO-12 filenames and sections are shown as text; an empty list renders nothing", async () => {
    const alert = vi.spyOn(window, "alert").mockImplementation(() => {});
    const user = userEvent.setup();
    const filename = "<img src=x onerror=alert(1)>.pdf";
    const section = "<script>x</script>";
    const { container, unmount } = render(
      <CitationList citations={[{ ...PDF, filename, page: 1, section }]} />,
    );
    const chip = screen.getByRole("button");
    expect(chip.textContent).toContain(filename);
    expect(chip.textContent).toContain(section);
    await user.click(chip);
    const dialog = await screen.findByRole("dialog");
    expect(dialog.textContent).toContain(filename);
    expect(dialog.textContent).toContain(section);
    expect(document.body.querySelector("img, script, [onerror]")).toBeNull();
    expect(alert).not.toHaveBeenCalled();
    unmount();
    const empty = render(<CitationList citations={[]} />);
    expect(empty.container).toBeEmptyDOMElement();
    expect(screen.queryByRole("list", { name: "Sources" })).toBeNull();
    expect(container).toBeDefined();
  });

  const six = Array.from({ length: 6 }, (_, i) => ({
    ...PDF,
    document_id: `d${i}`,
    filename: `File${i}.pdf`,
  }));

  it("UI-spec checks 8 and 16: chip shape, 4 px icon gap and 44 px on coarse pointers", () => {
    render(<CitationList citations={six} />);
    const buttons = within(
      screen.getByRole("list", { name: "Sources" }),
    ).getAllByRole("button");
    expect(buttons).toHaveLength(5);
    for (const b of buttons) {
      const tokens = b.className.split(/\s+/);
      for (const t of [
        "gap-1",
        "min-h-8",
        "pointer-coarse:min-h-11",
        "rounded-sm",
        "border",
        "border-border",
        "bg-subtle",
        "px-2",
        "py-1",
        "text-[12.5px]",
        "leading-[18px]",
        "text-fg-muted",
      ])
        expect(tokens).toContain(t);
      expect(tokens).not.toContain("gap-1.5");
    }
    for (const b of buttons.slice(0, 4))
      expect(b.querySelector("svg")).toHaveAttribute("width", "16");
  });

  it("UI-spec check 11: popover is 288 px, 10 px radius, overlay shadow, no ring", async () => {
    const user = userEvent.setup();
    render(<CitationList citations={[PDF]} />);
    await user.click(screen.getByRole("button", { name: PDF_LABEL }));
    const dialog = await screen.findByRole("dialog", {
      name: "Source details",
    });
    const tokens = dialog.className.split(/\s+/);
    for (const t of [
      "w-72",
      "max-w-[calc(100vw-32px)]",
      "rounded-[10px]",
      "border",
      "border-border",
      "bg-surface",
      "p-3",
      "shadow-(--shadow-overlay)",
      "ring-0",
      "duration-150",
      "motion-reduce:animate-none",
    ])
      expect(tokens).toContain(t);
    expect(tokens).not.toContain("rounded-md");
    const dl = dialog.querySelector("dl") as HTMLElement;
    expect(dl.className).toContain("text-[12.5px]");
    expect(dl.className).toContain("leading-[18px]");
  });

  it('UI-spec check 10: after "+N more" focus moves to the first newly revealed chip', async () => {
    const user = userEvent.setup();
    const fifth = "File4.pdf · p. 4 · Annual leave";
    const a = render(<CitationList citations={six} />);
    // case c: nothing focused on mount
    expect(document.activeElement).toBe(document.body);
    // case a: mouse
    await user.click(screen.getByRole("button", { name: "+2 more" }));
    expect(screen.getByRole("button", { name: fifth })).toHaveFocus();
    expect(document.activeElement).not.toBe(document.body);
    a.unmount();
    // case b: keyboard
    render(<CitationList citations={six} />);
    for (let i = 0; i < 5; i++) await user.tab();
    expect(screen.getByRole("button", { name: "+2 more" })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: fifth })).toHaveFocus();
    await user.tab();
    expect(
      screen.getByRole("button", { name: "File5.pdf · p. 4 · Annual leave" }),
    ).toHaveFocus();
  });

  it("runtime fix: a long unbroken file name can shrink and wrap inside the 288 px card", async () => {
    const user = userEvent.setup();
    const long: Citation = { ...PDF, filename: "A".repeat(51) + ".pdf" };
    render(<CitationList citations={[long]} />);
    await user.click(screen.getByRole("button", { name: /^A{51}\.pdf/ }));
    const dialog = await screen.findByRole("dialog", {
      name: "Source details",
    });
    const dl = dialog.querySelector("dl") as HTMLElement;
    expect(dl.className).toContain("grid-cols-[auto_minmax(0,1fr)]");
    const dd = within(dialog).getByText(long.filename);
    expect(dd.tagName).toBe("DD");
    const tokens = dd.className.split(/\s+/);
    expect(tokens).toContain("min-w-0");
    expect(tokens).toContain("[overflow-wrap:anywhere]");
  });
});
