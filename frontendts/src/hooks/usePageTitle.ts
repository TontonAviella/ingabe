import { useEffect } from 'react';

const APP = 'Ingabe · Noza Labs'; // as in index.html

/** What the browser's tab, its history and a screen reader call this page: "Hillside farm · Ingabe". Until 2026-12-22 every page
 * had the app's own title, and two open maps could not be told apart. */
export function usePageTitle(page: string | null | undefined) {
  useEffect(() => {
    if (!page) return;
    document.title = page.includes('Ingabe') ? page : `${page} · Ingabe`;
    return () => {
      document.title = APP;
    };
  }, [page]);
}
