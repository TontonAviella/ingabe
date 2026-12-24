import type { Map as MLMap } from 'maplibre-gl';

/**
 * Keeps the map in sight with the 3D hills on. For the time of a move MapLibre (5.18) holds the height of the ground under
 * the camera; after a move by hand it lets go, after one the app made (fitBounds, easeTo, flyTo) it never does. A map that
 * was moved before its hills had come kept a ground at 0 m while the land was drawn at 2,300 m: the camera stood under
 * the land and the page stayed black until somebody scrolled (24 Dec 2026).
 */
export function followTheGround(map: MLMap): void {
  map.on('moveend', () => {
    if (map.isMoving()) return; // the next move has begun, or a hand is on the map: its own end lets go
    (map as unknown as { _elevationFreeze: boolean })._elevationFreeze = false;
    map.triggerRepaint(); // the ground's height is taken again when the map is drawn
  });
}
