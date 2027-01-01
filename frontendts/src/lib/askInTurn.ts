/**
 * Sage answers one question at a time in a chat. One asked while she still answers is refused by the server (409); it used to be an
 * error for the reader, who had to send it again. It waits here and goes by itself when she is free, each in its turn. Every chat has
 * a queue of its own: in another one she may be free.
 */

const ASK_AGAIN_MS = 3_000;
/** Sage's longest answer is three minutes: after that much and a little more the server's own words are shown. */
const LONGEST_WAIT_MS = 200_000;

const last = new Map<number, Promise<unknown>>();

export function sendWhenFree(conversation: number, send: () => Promise<Response>): Promise<Response> {
  const mine = (last.get(conversation) ?? Promise.resolve()).then(async () => {
    const since = Date.now();
    let response = await send();
    while (response.status === 409 && Date.now() - since < LONGEST_WAIT_MS) {
      await new Promise((ready) => setTimeout(ready, ASK_AGAIN_MS));
      response = await send();
    }
    return response;
  });
  const done = () => undefined;
  last.set(conversation, mine.then(done, done)); // one that could not be sent does not hold the next
  return mine;
}
