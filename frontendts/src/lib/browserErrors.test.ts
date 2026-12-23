import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { reportBrowserError } from '@/lib/browserErrors';

const missing = new TypeError('Failed to fetch dynamically imported module: /assets/MapsList.js');
const send = vi.fn((_url: string, _request: RequestInit) => Promise.resolve(new Response()));

beforeEach(() => {
  send.mockClear();
  vi.stubGlobal('fetch', send);
});
afterEach(() => {
  vi.unstubAllGlobals();
});

it("does not send a release's old file, for which the page loads itself again", () => {
  reportBrowserError('promise_error', missing);
  expect(send).not.toHaveBeenCalled();
});

it('sends it when a screen crashed on it, as that screen says', () => {
  reportBrowserError('react_crash', missing, 'at Lazy');
  expect(send).toHaveBeenCalledTimes(1);
  expect(JSON.parse(String(send.mock.calls[0]?.[1].body))).toMatchObject({ kind: 'react_crash', message: missing.message });
});
