import { useEffect, useRef } from 'react';

/** What had the focus is gone, and the browser left it nowhere. */
const nowhere = () => document.activeElement === document.body;

/** A card takes the place of the list it was opened from, and the list that of the card: each time what was pressed is gone,
 * and whoever works with keys, or hears the page, is left at its very top. This takes them to the card's name (the ref goes
 * there) and, when the card closes, back to its row, which says `data-<kind>={name}`, or to the first row where it has none.
 * Whoever is elsewhere, on the map or in the question box, stays; and the list stays where it was read (useCardPlace). */
export function useCardFocus<T extends HTMLElement = HTMLHeadingElement>(kind: 'land' | 'answer', name: string) {
  const start = useRef<T>(null);
  useEffect(() => {
    if (nowhere()) start.current?.focus();
    return () => {
      for (const row of [`[data-${kind}="${name}"]`, `[data-${kind}]`]) {
        if (nowhere()) document.querySelector<HTMLElement>(row)?.focus({ preventScroll: true });
      }
    };
  }, [kind, name]);
  return start;
}
