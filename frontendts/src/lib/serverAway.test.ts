import { describe, expect, it } from 'vitest';
import { isConnectionFailure, NO_CONNECTION_TRY_AGAIN, TOOK_TOO_LONG } from './mapLoadError';
import { getProjectViewLoadState, shouldRetryProjectQuery } from './projectViewLoadState';
import { askAgain, askAgainIn, serverIsAway } from './serverAway';
import { ServerError, serverError } from './serverError';

const gateway = (status: number) =>
  serverError(new Response('<html>Bad gateway</html>', { status, headers: { 'content-type': 'text/html' } }));
const app = (status: number) =>
  serverError(new Response('{"detail":"The archive is closed"}', { status, headers: { 'content-type': 'application/json' } }));

describe('a server that is away is asked until it answers', () => {
  it("no error of our own starts with a browser's words for a lost connection: a refusal was asked for ever", () => {
    const files = import.meta.glob<string>(['/src/**/*.{ts,tsx}', '!/src/**/*.test.*'], { query: '?raw', import: 'default', eager: true });
    const said = Object.entries(files).flatMap(([file, text]) =>
      [...text.matchAll(/new \w*Error\((['"`])(.*?)\1/g)].filter(([, , words]) => isConnectionFailure(undefined, words)).map(() => file),
    );
    expect(Object.keys(files).length).toBeGreaterThan(100);
    expect(said).toEqual([]);
  });

  it.each([502, 503, 520, 521, 522, 523, 530])('a gateway with nobody behind it (%i) is away', async (status) => {
    expect(askAgain(500, await gateway(status))).toBe(true);
  });

  it('so is a phone without a connection, in the words of each browser', () => {
    expect(serverIsAway(new ServerError(0, NO_CONNECTION_TRY_AGAIN, true))).toBe(true);
    for (const words of ['Failed to fetch', 'NetworkError when attempting to fetch resource.', 'Load failed'])
      expect(serverIsAway(new TypeError(words))).toBe(true);
  });

  it("a refusal, a fault, a slow answer or the app's own 502 is asked three times more, not for ever", async () => {
    const others = [
      await app(502),
      await app(404),
      await gateway(500),
      await gateway(504),
      new ServerError(0, TOOK_TOO_LONG),
      new Error('odd'),
    ];
    for (const error of others) {
      expect(askAgain(2, error)).toBe(true);
      expect(askAgain(3, error)).toBe(false);
    }
  });

  it('never waits longer than five seconds for the next try', () => {
    expect([0, 1, 2, 3, 50].map(askAgainIn)).toEqual([1000, 2000, 4000, 5000, 5000]);
  });
});

describe('a map that is open', () => {
  const open = (projectError: unknown, mapError: unknown) => getProjectViewLoadState({ id: 'P' }, 'M', projectError, mapError, true).kind;

  it('stays open when reading it again fails', async () => {
    expect(open(await gateway(500), null)).toBe('ready');
    expect(open(null, await gateway(500))).toBe('ready');
  });

  it('is taken away when it is gone', () => {
    expect(open(new Error('Project not found'), null)).toBe('error');
    expect(open(null, new Error('Map not found'))).toBe('error');
    expect(shouldRetryProjectQuery(0, new Error('Map not found'))).toBe(false);
  });

  it('is not open before its map came', async () => {
    expect(getProjectViewLoadState({ id: 'P' }, 'M', null, await gateway(500), false).kind).toBe('error');
  });
});
