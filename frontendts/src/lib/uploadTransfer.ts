// How uploads share a person's connection: files one after the other, and each piece of a file sent until it
// arrives. On 2026-12-15 172 photos started together; split over one connection no piece finished within its
// 15-minute limit, and every one was cut off at once.

import { refusedWithoutWords } from './mapLoadError';

/** Files wait here for their turn. `take()` resolves to the function that lets the next one start. */
export function createTurns() {
  let last: Promise<void> = Promise.resolve();
  return {
    take(): Promise<() => void> {
      let leave!: () => void;
      const mine = new Promise<void>((resolve) => {
        leave = resolve;
      });
      const before = last;
      last = before.then(() => mine);
      return before.then(() => leave);
    },
  };
}

// A piece is given up only when nothing moves, however slow the connection.
const STALLED_MS = 2 * 60 * 1000;
// Waits between tries of one piece: about five minutes of no connection before the file stops.
export const RETRY_WAITS_MS = [1, 2, 4, 8, 15, 30, 60, 60, 60, 60].map((s) => s * 1000);

export class UploadRefused extends Error {}

/** Send one piece once. Rejects with UploadRefused when trying again cannot help. */
export function putPiece(url: string, piece: Blob, onSent: (bytes: number) => void): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let timer: ReturnType<typeof setTimeout>;
    const alive = () => {
      clearTimeout(timer);
      timer = setTimeout(() => xhr.abort(), STALLED_MS);
    };
    const fail = (error: Error) => {
      clearTimeout(timer);
      reject(error);
    };
    xhr.upload.addEventListener('progress', (ev) => {
      alive();
      if (ev.lengthComputable) onSent(ev.loaded);
    });
    xhr.addEventListener('load', () => {
      clearTimeout(timer);
      if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.responseText);
      else if ([401, 403, 404, 413].includes(xhr.status)) fail(new UploadRefused(refusedWithoutWords(xhr.status)));
      else fail(new Error(refusedWithoutWords(xhr.status)));
    });
    xhr.addEventListener('error', () => fail(new Error('connection dropped')));
    xhr.addEventListener('abort', () => fail(new Error('connection stalled')));
    xhr.open('PUT', url);
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    alive();
    xhr.send(piece);
  });
}

/** Send one piece until it arrives; after the last try, an error in words for the person. */
export async function sendPiece(url: string, piece: Blob, onSent: (bytes: number) => void): Promise<string> {
  for (let attempt = 0; ; attempt++) {
    try {
      onSent(0);
      return await putPiece(url, piece, onSent);
    } catch (e) {
      if (e instanceof UploadRefused) throw e;
      if (attempt >= RETRY_WAITS_MS.length) {
        throw new Error('The connection kept dropping. Add the same files again to carry on from where it stopped.');
      }
      await new Promise((r) => setTimeout(r, RETRY_WAITS_MS[attempt]));
    }
  }
}

export type UploadOutcome<T> = { state: 'working' } | { state: 'done'; layer: T } | { state: 'failed'; detail: string };

/** The proxy in front of the server stopped waiting (504, 524), or the connection went: the work goes on there. */
export const stoppedWaiting = (status: number) => status === 504 || status === 522 || status === 524;

const ASK_EVERY_MS = 5000;
const ASK_FOR_MS = 60 * 60 * 1000;

/** Ask until the server has finished preparing an upload. */
export async function waitForOutcome<T>(ask: () => Promise<Response>): Promise<T> {
  const until = Date.now() + ASK_FOR_MS;
  while (Date.now() < until) {
    await new Promise((r) => setTimeout(r, ASK_EVERY_MS));
    const res = await ask().catch(() => null);
    if (!res?.ok) continue; // a missed answer is asked again
    const outcome = (await res.json()) as UploadOutcome<T>;
    if (outcome.state === 'done') return outcome.layer;
    if (outcome.state === 'failed') throw new Error(outcome.detail);
  }
  throw new Error('This is taking longer than expected. Refresh the page later to see if it is ready.');
}
