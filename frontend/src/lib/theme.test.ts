/// <reference types="node" />
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import indexHtml from "../../index.html?raw";
import { readFileSync } from "node:fs";
import path from "node:path";
import { readStoredTheme, useTheme } from "./theme";

const components = import.meta.glob("../{components,pages}/**/*.tsx", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

// vitest blanks `?raw` CSS imports, so read the file directly.
const tokensCss = readFileSync(
  path.resolve(import.meta.dirname, "../styles/tokens.css"),
  "utf8",
);

type Listener = () => void;

function stubMatchMedia(initialDark: boolean) {
  let dark = initialDark;
  const listeners = new Set<Listener>();
  const mq = {
    get matches() {
      return dark;
    },
    addEventListener: (_: string, l: Listener) => listeners.add(l),
    removeEventListener: (_: string, l: Listener) => listeners.delete(l),
  };
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => mq),
  );
  return {
    listeners,
    fire(next: boolean) {
      dark = next;
      for (const l of [...listeners]) l();
    },
  };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  document.documentElement.classList.remove("dark");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const isDark = () => document.documentElement.classList.contains("dark");

describe("theme", () => {
  it("1 readStoredTheme defaults to system and rejects invalid values", () => {
    expect(readStoredTheme()).toBe("system");
    localStorage.setItem("theme", "dark");
    expect(readStoredTheme()).toBe("dark");
    localStorage.setItem("theme", "blue");
    expect(readStoredTheme()).toBe("system");
  });

  it("2 useTheme on mount applies the OS dark preference without writing storage (NFR-1.7-01)", () => {
    stubMatchMedia(true);
    renderHook(() => useTheme());
    expect(isDark()).toBe(true);
    expect(localStorage.length).toBe(0);
  });

  it('3 setTheme("dark") and setTheme("light") toggle the class and persist the choice', () => {
    stubMatchMedia(false);
    const { result } = renderHook(() => useTheme());
    act(() => result.current.setTheme("dark"));
    expect(isDark()).toBe(true);
    expect(localStorage.getItem("theme")).toBe("dark");
    act(() => result.current.setTheme("light"));
    expect(isDark()).toBe(false);
    expect(localStorage.getItem("theme")).toBe("light");
  });

  it("4 system mode follows an OS change live, other modes ignore it", () => {
    const mq = stubMatchMedia(false);
    const { result } = renderHook(() => useTheme());
    expect(isDark()).toBe(false);
    act(() => mq.fire(true));
    expect(isDark()).toBe(true);
    act(() => result.current.setTheme("light"));
    expect(isDark()).toBe(false);
    act(() => mq.fire(true));
    expect(isDark()).toBe(false);
    expect(mq.listeners.size).toBe(0);
  });

  it("5 storage that throws does not crash and falls back to system", () => {
    stubMatchMedia(false);
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    const { result } = renderHook(() => useTheme());
    expect(result.current.theme).toBe("system");
    act(() => result.current.setTheme("dark"));
    expect(isDark()).toBe(true);
  });

  it("6 missing matchMedia does not crash and renders light", () => {
    vi.stubGlobal("matchMedia", undefined);
    expect(() => renderHook(() => useTheme())).not.toThrow();
    expect(isDark()).toBe(false);
  });

  it("7 index.html has the no-flash theme script in head before the app module", () => {
    const head = indexHtml.slice(
      indexHtml.indexOf("<head>"),
      indexHtml.indexOf("</head>"),
    );
    const script = head.match(/<script>([\s\S]*?)<\/script>/);
    expect(script).not.toBeNull();
    expect(script![1]).toMatch(/localStorage\.getItem\(["']theme["']\)/);
    expect(script![1]).toMatch(/classList\.toggle\(["']dark["']/);
    expect(indexHtml.indexOf("<script>")).toBeLessThan(
      indexHtml.indexOf("/src/main.tsx"),
    );
  });

  it("8 tokens.css defines every UI spec token for light and dark", () => {
    const light = tokensCss.slice(
      tokensCss.indexOf(":root"),
      tokensCss.indexOf(".dark"),
    );
    const dark = tokensCss.slice(tokensCss.indexOf(".dark"));
    const rows: Array<[string, string, string]> = [
      ["background", "#FAF9F6", "#1C1B19"],
      ["surface", "#FFFFFF", "#262522"],
      ["sidebar", "#F3F1EC", "#171615"],
      ["subtle", "#EEEBE5", "#302E2B"],
      ["border", "#E3DFD7", "#3A3834"],
      ["input-border", "#8E897F", "#76716A"],
      ["text-primary", "#1F1E1C", "#ECEAE4"],
      ["text-secondary", "#5F5B54", "#B2ADA4"],
      ["text-tertiary", "#77726A", "#9A958C"],
      ["accent", "#A84B24", "#E0875F"],
      ["accent-hover", "#923F1D", "#E99A77"],
      ["on-accent", "#FFFFFF", "#1C1B19"],
      ["success", "#2A7348", "#6CC08E"],
      ["warning", "#8C5900", "#E2AE54"],
      ["danger", "#B3261E", "#F28B82"],
    ];
    for (const [name, l, d] of rows) {
      expect(light).toMatch(new RegExp(`--ei-${name}:\\s*${l}`, "i"));
      expect(dark).toMatch(new RegExp(`--ei-${name}:\\s*${d}`, "i"));
    }
    expect(light).toContain("color-scheme: light");
    expect(dark).toContain("color-scheme: dark");
    expect(tokensCss).toMatch(/--primary:\s*var\(--ei-accent\)/);
  });

  it("9 no raw hex colours in app components or pages", () => {
    const offenders = Object.entries(components)
      .filter(([path]) => !path.includes("/components/ui/"))
      .filter(([, src]) =>
        /#[0-9a-fA-F]{3,8}\b/.test(src.replace(/href="#main"/g, "")),
      )
      .map(([path]) => path);
    expect(offenders).toEqual([]);
  });
});
