// The server goes away: about a minute at every release, and whenever a phone loses its connection. That is no failure of
// a map, a chat or a sign-in. What was asked for is asked for again until it is answered, what is on the screen stays, and
// one line says so. (Until 25 Dec 2026 a page gave up after seven seconds and stayed broken until the person loaded it
// again: "Couldn't open this map" over a map that was open, a black map, "You're signed out" to people who were not.)

import type { DefaultOptions } from '@tanstack/react-query';
import { isConnectionFailure } from './mapLoadError';

/** Nobody answered behind the gateway: its own 502 and 503, or Cloudflare's 520 to 523 and 530. The app's own refusals
 * come as JSON, and a 504 or 524 is a server that is there and slow: asking for ever would only make it slower. */
export function nobodyAnswered(status: number, contentType: string | null | undefined): boolean {
  const gateway = status === 502 || status === 503 || (status >= 520 && status <= 523) || status === 530;
  return gateway && !contentType?.includes('json');
}

/** true when a request of the app failed because the server was away, not because of what was asked. */
export function serverIsAway(error: unknown): boolean {
  if (!(error instanceof Error)) return false;
  return 'away' in error ? error.away === true : isConnectionFailure(undefined, error.message);
}

/** React Query's `retry`: a server that is away is asked until it answers, anything else three times more. */
export const askAgain = (count: number, error: unknown): boolean => serverIsAway(error) || count < 3;

/** For what the screen is whole without: asked again only while the server is away; any other answer is final. A request
 *  that went astray between two masts was not asked again, and its part of the screen stayed empty (2027-01-01). */
export const askWhileAway = (_: number, error: Error): boolean => serverIsAway(error);

/** A refusal (400 to 499: there is none here, or not for this person) is final. */
function refused(error: unknown): boolean {
  const status = error instanceof Error && 'status' in error ? Number(error.status) : 0;
  return status >= 400 && status < 500;
}

/** Anything but a refusal is asked again. */
export const askUnlessRefused = (count: number, error: Error): boolean => !refused(error) && askAgain(count, error);

const A_MINUTE = 60_000; // the server leaves an outside service that failed alone for as long

/** React Query's `refetchInterval`, for what comes from outside services (the land register, the satellites' archives): given up, it is
 * asked for again each minute until it is there, by itself. */
export const eachMinuteUntilThere = ({ state }: { state: { status: string; error: unknown } }): number | false =>
  state.status === 'error' && !refused(state.error) ? A_MINUTE : false;

/** React Query's `retryDelay`: 1, 2, 4, then every 5 seconds, so a page is back soon after the server is. */
export const askAgainIn = (attempt: number): number => Math.min(1000 * 2 ** attempt, 5000);

/** How every screen asks the server, where it does not say otherwise itself. */
export const HOW_WE_ASK: DefaultOptions = {
  queries: {
    refetchOnWindowFocus: false,
    retry: askAgain, // a server that is away is asked until it answers
    retryDelay: askAgainIn,
    staleTime: 30_000, // what came within the last 30 seconds is not asked for again
    gcTime: 5 * 60_000, // what no screen shows is forgotten after five minutes
    networkMode: 'online', // nothing is asked while the browser says it has no connection
  },
  mutations: { retry: 1, networkMode: 'online' },
};
