/** Test helpers for the chat SSE stream (wire format of backend/app/core/sse.py). */
export function sseFrame(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}

export interface ControlledSse {
  response: Response;
  push(event: string, data: unknown): void;
  pushRaw(text: string): void;
  close(): void;
  fail(err: unknown): void;
}

/** A Response whose body the test feeds frame by frame. */
export function controlledSse(): ControlledSse {
  const encoder = new TextEncoder();
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  let finished = false;
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
    cancel() {
      finished = true;
    },
  });
  const response = new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
  const pushRaw = (text: string) => {
    if (finished) return;
    controller.enqueue(encoder.encode(text));
  };
  return {
    response,
    push: (event, data) => pushRaw(sseFrame(event, data)),
    pushRaw,
    close() {
      if (finished) return;
      finished = true;
      controller.close();
    },
    fail(err) {
      if (finished) return;
      finished = true;
      controller.error(err);
    },
  };
}

/** A Response with a fixed body string. */
export function sseResponse(text: string): Response {
  return new Response(text, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}
