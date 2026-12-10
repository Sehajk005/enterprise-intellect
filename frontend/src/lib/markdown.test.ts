import { describe, expect, it } from "vitest";
import { ANSWER_SANITIZE_SCHEMA, rehypeRawToText } from "./markdown";

describe("markdown helpers", () => {
  it("ISO-12 rehypeRawToText turns raw nodes into text at any depth", () => {
    const tree = {
      type: "root",
      children: [
        { type: "raw", value: "<script>alert(1)</script>" },
        {
          type: "element",
          children: [
            { type: "text", value: "See " },
            { type: "raw", value: "<img src=x onerror=alert(1)>" },
          ],
        },
      ],
    };
    rehypeRawToText()(tree);
    expect(tree.children[0]).toEqual({
      type: "text",
      value: "<script>alert(1)</script>",
    });
    const p = tree.children[1] as { type: string; children: unknown[] };
    expect(p.type).toBe("element");
    expect(p.children[0]).toEqual({ type: "text", value: "See " });
    expect(p.children[1]).toEqual({
      type: "text",
      value: "<img src=x onerror=alert(1)>",
    });
  });

  it("ANSWER_SANITIZE_SCHEMA drops img and keeps the markdown tags", () => {
    const tags = ANSWER_SANITIZE_SCHEMA.tagNames ?? [];
    for (const t of ["img", "script", "style", "iframe"])
      expect(tags).not.toContain(t);
    for (const t of [
      "p",
      "strong",
      "em",
      "ul",
      "ol",
      "li",
      "code",
      "pre",
      "a",
      "blockquote",
      "h1",
      "h6",
    ])
      expect(tags).toContain(t);
  });
});
