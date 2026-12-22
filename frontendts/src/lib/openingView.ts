import { isPhotoInspectionLayer } from './inspectionPhoto';
import type { MapLayer } from './types';

// Where a map opens, and which of its layers it opens with.
//
// Until 2026-12-21 a map opened on the box of all its layers, at a zoom worked out for a window 512 pixels wide. One
// photo taken on the way to the farm, far from the others, was enough to make the farm a patch in the middle of the
// screen, and the 172 dots of the places its photos were taken from covered the crops.

export type Box = [west: number, south: number, east: number, north: number];

/** A photo of a few metres opens no closer than this: past it there is only ground, and nothing says where it is. */
export const OPENING_MAX_ZOOM = 20;

/** A photo of a farm is a few kilometres wide at most (about 11 km here); a wider picture is a background. */
const FARM_DEGREES = 0.1;

function box(bounds: number[] | null | undefined): Box | null {
  return bounds?.length === 4 && bounds.every(Number.isFinite) ? (bounds as Box) : null;
}

function overlap(a: Box, b: Box): boolean {
  return a[0] <= b[2] && b[0] <= a[2] && a[1] <= b[3] && b[1] <= a[3];
}

/** The boxes of the farm photos among these layers. */
export function photoBoxes(layers: readonly MapLayer[]): Box[] {
  return layers
    .filter((layer) => layer.type === 'raster')
    .map((layer) => box(layer.bounds))
    .filter((b): b is Box => b !== null && b[2] - b[0] <= FARM_DEGREES && b[3] - b[1] <= FARM_DEGREES);
}

/** The box a map opens on: its farm photos, else all its layers. Null when nothing says where it is, or when the
 * layers reach around the world (the server's own centre is used then). */
export function openingBox(layers: readonly MapLayer[]): Box | null {
  const photos = photoBoxes(layers);
  const boxes = photos.length ? photos : layers.map((layer) => box(layer.bounds)).filter((b): b is Box => b !== null);
  if (boxes.length === 0) return null;
  const all: Box = [
    Math.min(...boxes.map((b) => b[0])),
    Math.min(...boxes.map((b) => b[1])),
    Math.max(...boxes.map((b) => b[2])),
    Math.max(...boxes.map((b) => b[3])),
  ];
  return all[2] - all[0] > 180 ? null : all;
}

/** Whether a layer shows before anyone has chosen. Everything does, except the places a drone took its photos from when
 * the map made of those photos is there: a person looking at the farm did not ask for them, and Layers turns them on.
 * Photos taken on the ground, with a phone, made no map: each was added to be seen. */
export function shownAtFirst(layer: MapLayer, layers: readonly MapLayer[]): boolean {
  if (!isPhotoInspectionLayer(layer) || layer.metadata?.photo_inspection?.on_ground) return true;
  const points = box(layer.bounds);
  return points === null || !photoBoxes(layers).some((photo) => overlap(photo, points));
}
