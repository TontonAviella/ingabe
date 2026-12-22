import { dayAndTime } from '@/lib/dates';
import type { FeatureFieldRow } from '@/lib/featureFields';
import type { MapLayer } from '@/lib/types';

// The photo behind a camera point of a photo inspection (a vector layer made
// from uploaded drone or field photos). The server names each photo by its
// SHA-256 and serves it to anyone who may view the layer.

const SHA256 = /^[0-9a-f]{64}$/;

// The original_format the upload gives a photo inspection: a ZIP of photos, or one photo
// (src/upload/handlers/photo_set_handler.py).
const INSPECTION_FORMATS = ['photo_zip', 'photo'];

/** True for a layer of camera points made from uploaded photos. */
export function isPhotoInspectionLayer(layer: MapLayer): boolean {
  return layer.type === 'vector' && INSPECTION_FORMATS.includes(layer.metadata?.original_format ?? '');
}

/** The photo behind a feature of `layerId` (its layer and SHA-256), or null when the feature is not a camera point. */
export function inspectionPhoto(
  layerId: unknown,
  properties: Record<string, unknown> | null | undefined,
): { layerId: string; sha256: string } | null {
  if (typeof layerId !== 'string' || !properties) return null;
  const { sha256, photo_key: photoKey } = properties;
  if (typeof photoKey !== 'string' || typeof sha256 !== 'string' || !SHA256.test(sha256)) return null;
  return { layerId, sha256 };
}

/** The URL of the inspection photo for a feature of `layerId`, or null when the feature is not a camera point. */
export function inspectionPhotoUrl(layerId: unknown, properties: Record<string, unknown> | null | undefined): string | null {
  const photo = inspectionPhoto(layerId, properties);
  return photo && `/api/layer/${encodeURIComponent(photo.layerId)}/photos/${photo.sha256}`;
}

// SURE_M in src/services/photo_inspections.py: a place further off than this names no farm.
export const SURE_M = 100;

export const farOff = (metres: number) => (metres < 950 ? `${Math.round(metres / 50) * 50} m` : `${(metres / 1000).toFixed(1)} km`);

/** What is said of a photo's place when its dot alone would say too much: the phone was not sure where it was. */
function placeSaid({ position_error_m: error, placed_by: by }: Record<string, unknown>): string | null {
  if (typeof by === 'string') return `As ${by}, taken moments apart: the phone was not yet sure`;
  if (typeof error === 'number' && error > SURE_M) return `May be ${farOff(error)} off: the phone was not sure`;
  return null;
}

/** What the card of a photo says beside the photo itself: when it was taken, from how high, and its file's name, to find
 * it again on one's own disk. Where it was taken is where its dot stands, and is put in words only when the phone was
 * not sure; its key, its size in pixels and the angles the camera wrote are for the machines. */
export function photoRows(properties: Record<string, unknown>): FeatureFieldRow[] {
  const rows: FeatureFieldRow[] = [];
  const taken = typeof properties.taken_at === 'string' ? new Date(properties.taken_at) : null;
  if (taken && !Number.isNaN(taken.getTime())) rows.push({ key: 'taken_at', label: 'Taken', value: dayAndTime(taken) });
  const height = properties.relative_altitude_m;
  if (typeof height === 'number') {
    rows.push({ key: 'relative_altitude_m', label: 'Height', value: `${Math.round(height)} m above take-off` });
  }
  const place = placeSaid(properties);
  if (place) rows.push({ key: 'position_error_m', label: 'Place', value: place });
  if (typeof properties.filename === 'string') rows.push({ key: 'filename', label: 'File', value: properties.filename });
  return rows;
}
