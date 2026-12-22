const KEY = 'ingabe.background';

/** The background this person chose, on this device. It was saved on the map itself until 2026-12-21: one person looking
 * at the street map changed it for everyone who opened the farm, and the map read as edited. */
export function chosenBackground(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null; // blocked storage: the map's own background shows
  }
}

export function keepBackground(name: string): void {
  try {
    localStorage.setItem(KEY, name);
  } catch {
    // private window or blocked storage: the choice lasts until the page is loaded again
  }
}
