// A window left open goes on running the files it was opened with, however many releases have come since: a repair reached
// people only once they loaded the page again, and nothing told them to (24 Dec 2026).

import { useEffect, useRef } from 'react';
import { toast } from 'sonner';

const MAIN_FILE = /\/assets\/index-[\w-]+\.js/;
const FIVE_MINUTES = 5 * 60_000;

/** The app's first file, named anew by every release that changes the page. None in development. */
const running = () => document.querySelector('script[type="module"][src*="/assets/index-"]')?.getAttribute('src')?.match(MAIN_FILE)?.[0];

/** true when the server now serves other files than this window runs. */
export async function newerIsOut(): Promise<boolean> {
  const mine = running();
  if (!mine) return false;
  const page = await fetch('/', { cache: 'no-store' });
  const served = page.ok ? (await page.text()).match(MAIN_FILE)?.[0] : undefined;
  return served !== undefined && served !== mine;
}

/** Looks for a new release every five minutes and when the window comes back into view. Going to another page (`place`)
 * then loads the new one; on a page that stays open the person chooses, for a page loaded again forgets what was typed. */
export function useNewVersion(place: string): void {
  const out = useRef(false);
  useEffect(() => {
    const look = async () => {
      if (out.current || document.visibilityState !== 'visible') return;
      const newer = await newerIsOut().catch(() => false); // no connection: the next look asks again
      if (!newer || out.current) return;
      out.current = true;
      toast('Ingabe was updated', {
        id: 'new-version',
        duration: Number.POSITIVE_INFINITY,
        action: { label: 'Load it', onClick: () => window.location.reload() },
      });
    };
    const every = window.setInterval(look, FIVE_MINUTES);
    document.addEventListener('visibilitychange', look);
    return () => {
      window.clearInterval(every);
      document.removeEventListener('visibilitychange', look);
    };
  }, []);
  // biome-ignore lint/correctness/useExhaustiveDependencies: going to another page is what this waits for
  useEffect(() => {
    if (out.current) window.location.reload();
  }, [place]);
}
