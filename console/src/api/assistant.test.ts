import { afterEach, describe, expect, it, vi } from "vitest";

import { askAssistant, type AnswerEvent } from "@/api/assistant";
import { ApiError } from "@/api/http";

function respond(body: BodyInit, init: ResponseInit = {}) {
  const fetch = vi.fn().mockResolvedValue(new Response(body, init));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

/** The text in chunks of a few bytes, so that events and characters are cut in the middle. */
function inPieces(text: string, size = 5): ReadableStream<Uint8Array<ArrayBuffer>> {
  const bytes = new TextEncoder().encode(text);
  return new ReadableStream({
    start(controller) {
      for (let at = 0; at < bytes.length; at += size)
        controller.enqueue(bytes.slice(at, at + size));
      controller.close();
    },
  });
}

async function ask() {
  const events: AnswerEvent[] = [];
  const answer = askAssistant("t", "o", "c", { content: "Hi" }, (event) => events.push(event));
  return { events, result: await answer.catch((error: unknown) => error) };
}

describe("askAssistant", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("reports what arrives and resolves with the result", async () => {
    const fetch = respond(
      inPieces(
        ": waiting\n\n" +
          'event: tool\ndata: {"name": "list_devices", "change": false}\n\n' +
          'event: text\ndata: {"text": "Zwölf\\n\\n🚀"}\n\n' +
          'event: done\ndata: {"messages": []}\n\n',
      ),
    );
    const { events, result } = await ask();
    expect(events).toEqual([
      { type: "tool", name: "list_devices", change: false },
      { type: "text", text: "Zwölf\n\n🚀" },
    ]);
    expect(result).toEqual({ messages: [] });
    expect(fetch.mock.calls[0]![0]).toMatch(/\/conversations\/c\/messages\?stream=1$/);
    expect(fetch.mock.calls[0]![1]).toMatchObject({
      method: "POST",
      headers: { Authorization: "Bearer t" },
    });
  });

  it("fails with the error of the response, or of the stream", async () => {
    respond('{"error":{"code":"rate_limited","message":"Too fast."}}', { status: 429 });
    expect((await ask()).result).toMatchObject({ status: 429, message: "Too fast." });

    respond(inPieces('event: error\ndata: {"status":424,"code":"x","message":"Broken."}\n\n'));
    const { result } = await ask();
    expect(result).toBeInstanceOf(ApiError);
    expect(result).toMatchObject({ status: 424, code: "x", message: "Broken." });
  });

  it("does not take a cut off stream for an answer", async () => {
    respond(inPieces('event: text\ndata: {"text": "You ha"}\n\nevent: done\ndata: {"mess'));
    const { result } = await ask();
    expect(result).toBeInstanceOf(TypeError);
    expect(result).not.toBeInstanceOf(ApiError);
  });
});
