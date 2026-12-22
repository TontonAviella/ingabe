// What to say when a piece of the map does not load.
//
// MapLibre reports every tile that fails, each with its own web address in the message. Shown as they come, a
// weak connection filled the screen with one red card per tile (a phone on a hillside, 2026-11-17). A dropped
// connection is not many errors: it is one thing, said once, and it is over when the map loads again.

/** The one line for a dropped connection. The same words every time, so it is shown once however many tiles fail. */
export const NO_CONNECTION = 'No connection. The map will finish loading when it returns.';

// What browsers say when a request never reached the server: Chrome, Firefox, Safari.
const NEVER_ARRIVED = /failed to fetch|networkerror|load failed|network connection was lost|internet connection appears to be offline/i;

/** true when a map request got no answer at all (the connection, not the server): status 0, or the browser's
 * own words for it. A status from the server (401, 404, 500) is an answer, so it is not this. */
export function isConnectionFailure(status: number | undefined, message: string | undefined): boolean {
  if (status !== undefined && status !== 0) return false;
  return status === 0 || NEVER_ARRIVED.test(message ?? '');
}

/** The line for a tile the server answered with an error. It names the status and not the tile's address, so
 * many failing tiles are one line. */
export function serverFailureMessage(status: number): string {
  return `Part of the map did not load (the server answered ${status}). Move the map to try again.`;
}

/** The line for a layer the server could not draw: too slow (502), or a query no map can show (422, 500). */
export function layerFailureMessage(status: number): string {
  if (status === 502) return 'This layer is taking long to load. Zoom in, or try again in a moment.';
  return "This layer can't be drawn as it is. Ask Sage to make it again.";
}

/** A piece of the map that failed for a reason only its makers can use: the reason goes to telemetry. */
export const PART_NOT_LOADED = 'Part of the map did not load. Move the map to try again.';

/** The line when there is no map at all, from what the map program said. */
export function noMapMessage(reason: string): string {
  if (/webgl/i.test(reason))
    return "This browser can't draw the map. Turn on graphics acceleration in its settings, or open Ingabe in another browser.";
  return 'The map did not open. Refresh the page to try again.';
}

/** A request of the app (not a map tile) that got no answer. */
export const NO_CONNECTION_TRY_AGAIN = 'No connection. Try again when it returns.';

/** A request the app itself gave up on after waiting. */
export const TOOK_TOO_LONG = 'The server took too long to answer. Try again.';

/** The line for a request the server refused without saying why in words. A gateway's 502, 503 or 504 is the
 * server not answering (a restart, an overload); anything else is named by its number, for whoever is asked. */
export function refusedWithoutWords(status: number): string {
  if (status === 502 || status === 503 || status === 504)
    return `The server is not answering right now (${status}). Try again in a moment.`;
  if (status === 401) return 'Your session ended. Refresh the page to sign in again.';
  if (status === 403) return 'You do not have access to this.';
  if (status === 404) return 'This was not found. It may have been removed.';
  return `That did not work (error ${status}). Try again.`;
}
