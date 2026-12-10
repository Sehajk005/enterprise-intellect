export interface SseFrame {
  event: string;
  data: string;
}

/**
 * Parses a text/event-stream body into frames. A frame without its terminating
 * blank line at EOF is dropped (SSE rule). Stops reading when the consumer stops.
 */
export async function* parseSse(
  body: ReadableStream<Uint8Array>,
  signal?: AbortSignal,
): AsyncGenerator<SseFrame> {
  const reader = body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let event = "";
  let data: string[] = [];
  let finished = false;

  const onAbort = () => {
    void reader.cancel().catch(() => {});
  };
  signal?.addEventListener("abort", onAbort, { once: true });

  function* lines(flush: boolean): Generator<string> {
    for (;;) {
      const m = /\r\n|\r|\n/.exec(buffer);
      if (m === null) return;
      // A trailing \r may be half of a \r\n split across chunks: wait for more.
      if (m[0] === "\r" && m.index === buffer.length - 1 && !flush) return;
      const line = buffer.slice(0, m.index);
      buffer = buffer.slice(m.index + m[0].length);
      yield line;
    }
  }

  function* handle(line: string): Generator<SseFrame> {
    if (line === "") {
      if (data.length > 0) {
        yield { event: event || "message", data: data.join("\n") };
      }
      event = "";
      data = [];
      return;
    }
    if (line.startsWith(":")) return;
    const i = line.indexOf(":");
    const field = i === -1 ? line : line.slice(0, i);
    let value = i === -1 ? "" : line.slice(i + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") event = value;
    else if (field === "data") data.push(value);
  }

  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        for (const line of lines(true)) yield* handle(line);
        // Any remaining partial line or open frame is discarded.
        finished = true;
        return;
      }
      buffer += decoder.decode(value, { stream: true });
      for (const line of lines(false)) yield* handle(line);
    }
  } finally {
    signal?.removeEventListener("abort", onAbort);
    if (!finished) await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
