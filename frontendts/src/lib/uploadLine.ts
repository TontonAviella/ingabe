/**
 * What the screen says while files go up. How far they are stood only under "Layers": on a slow line somebody who had added 172
 * photos saw a map that did nothing for minutes (2027-01-01).
 */
import type { UploadingFile } from '@/lib/frontend-types';

export const UPLOADS_TOAST = 'uploads';
/** From here on everything has arrived and the server makes it ready (ProjectView's uploadFile). */
const ARRIVED = 92;

/** One line for all files that are still going up, in steps of five percent so that it can also be read aloud; null when none is. */
export function uploadLine(files: readonly UploadingFile[]): string | null {
  const going = files.filter((one) => one.status === 'uploading');
  if (going.length === 0) return null;
  // photos added together travel as one packed file, which nobody has added
  const what = going.length === 1 ? going[0].file.name.replace(/^(\d+ photos?)\.zip$/, '$1') : `${going.length} files`;
  if (going.every((one) => one.progress >= ARRIVED)) return `Getting ${what} ready…`;
  const arrived = going.reduce((sum, one) => sum + Math.min(1, one.progress / ARRIVED), 0) / going.length;
  return `Adding ${what}: ${Math.min(95, Math.floor(arrived * 20) * 5)}%`;
}
