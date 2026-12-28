import type { Map as MLMap } from 'maplibre-gl';
import { type Covered, drawerPadding, OURS } from '@/components/MapDrawer';
import { boundsOf } from '@/lib/outlineBounds';

export const MOST_ZOOM = 20; // a small field, or the place of one photo, is shown this close at most
const MAP_BUTTONS_PX = 72; // the map's own buttons, at its right: a corner under them could not be taken hold of

/** Brings a whole outline, all its pieces, into the part of the map the drawer leaves free: closer when it was a speck on
 * the screen (`closest`: how close at most), further out when the map was left so close that its line ran off. `covered`: what
 * lies over a phone's map, where that is not the drawer's sheet. */
export function showOutline(
  map: MLMap | null,
  outline: GeoJSON.Polygon | GeoJSON.MultiPolygon,
  centre: [number, number],
  closest = MOST_ZOOM,
  covered?: Covered,
) {
  const free = drawerPadding(covered);
  const room = free && { ...free, right: Math.max(free.right, MAP_BUTTONS_PX) };
  const pieces = outline.type === 'Polygon' ? [outline.coordinates] : outline.coordinates;
  const box = boundsOf(pieces.flatMap((rings) => rings[0] ?? []));
  // no camera: the room left is smaller than what the drawer takes (a phone on its side); a fit would then leave the map
  // where it was, so the field is centred
  const camera = room && box ? map?.cameraForBounds(box, { padding: room, maxZoom: closest, bearing: map.getBearing() }) : undefined;
  if (camera) map?.easeTo({ ...camera, duration: 600 }, OURS);
  else map?.easeTo({ center: centre, offset: room ? [0, (room.top - room.bottom) / 2] : [0, -140] }, OURS);
}
