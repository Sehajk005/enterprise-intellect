import { describe, expect, it } from "vitest";
import { parseSse, type SseFrame } from "./sse";

function bodyOf(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(c) {
      for (const ch of chunks) c.enqueue(ch);
      c.close();
    },
  });
}
async function collect(body: ReadableStream<Uint8Array>): Promise<SseFrame[]> {
  const out: SseFrame[] = [];
  for await (const f of parseSse(body)) out.push(f);
  return out;
}

describe("parseSse", () => {
  it("joins frames split across chunks, including inside a multi-byte character", async () => {
    const bytes = new TextEncoder().encode(
      'event: token\ndata: {"text":"café"}\n\nevent: done\ndata: {}\n\n',
    );
    for (let i = 1; i < bytes.length; i++) {
      const frames = await collect(bodyOf([bytes.slice(0, i), bytes.slice(i)]));
      expect(frames).toEqual([
        { event: "token", data: '{"text":"café"}' },
        { event: "done", data: "{}" },
      ]);
    }
  });

  it("handles CRLF, comments, multi-line data, no space after colon", async () => {
    const text =
      ": ping\r\nevent:meta\r\ndata:one\r\ndata: two\r\n\r\ndata: x\n\n";
    const frames = await collect(bodyOf([new TextEncoder().encode(text)]));
    expect(frames).toEqual([
      { event: "meta", data: "one\ntwo" },
      { event: "message", data: "x" },
    ]);
  });

  it("drops an unterminated frame at EOF", async () => {
    const frames = await collect(
      bodyOf([new TextEncoder().encode("event: done\ndata: {}")]),
    );
    expect(frames).toEqual([]);
  });
});
