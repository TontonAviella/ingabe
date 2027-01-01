import { keepIt, readKept } from '@/lib/keptRecord';

// Somebody who comes back to a map is told when the satellite has seen the land again since they were last here.

const KEY = 'ingabe.landSeen'; // a land and the kind of its map -> the newest day this browser has shown of it
const before = new Map<string, string | undefined>(); // the same when this visit began: what is new stays new until they leave

/** Whether this day is newer than the one they saw when they were last here; the first time nothing is. */
export function newSinceLastVisit(land: string, newest: string): boolean {
  const kept = readKept<string>(KEY);
  if (!before.has(land)) before.set(land, kept[land]);
  if (newest > (kept[land] ?? '')) keepIt(KEY, { ...kept, [land]: newest });
  const last = before.get(land);
  return !!last && newest > last;
}

/** For the tests: as when the page is opened anew. */
export const openedAnew = () => before.clear();
