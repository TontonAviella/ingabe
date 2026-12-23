import { type ComponentType, type LazyExoticComponent, lazy } from 'react';

// Every release replaces the app's files, so a page left open during one asks for a file that is gone. Loading the page
// again brings the new files. Once a minute at most: a file that stays missing must end in a message, not in a loop.

const LAST = 'loaded-again-at';
const A_MINUTE = 60_000;
let onItsWay = false;

/** Loads the page again for its new files; false when that was just tried and did not help. */
function loadAgain(): boolean {
  if (onItsWay) return true;
  if (Date.now() - Number(sessionStorage.getItem(LAST) ?? 0) < A_MINUTE) return false;
  sessionStorage.setItem(LAST, String(Date.now()));
  onItsWay = true;
  window.location.reload();
  return true;
}

/** Vite tells of every file it could not load, also those no page waits for; call once, before the app renders. The
 * event is left as it is: stopping it hands the caller nothing in place of the file, and the caller crashes on that. */
export function watchMissingFiles(): void {
  window.addEventListener('vite:preloadError', loadAgain);
}

/** React's lazy, for a page: while the page loads again it keeps waiting, so nobody sees it break first. */
export function lazyPage<T extends ComponentType<any>>(load: () => Promise<{ default: T }>): LazyExoticComponent<T> {
  return lazy(() =>
    load().catch((error: unknown) => {
      if (loadAgain()) return new Promise<never>(() => undefined);
      throw error;
    }),
  );
}
