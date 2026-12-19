import type { CircleLayerSpecification, ExpressionSpecification } from 'maplibre-gl';

// How the plants of a count Sage draws look (a count's layer, when a person asks about a plot): circles, never dots
// (Roger, 18 Dec 2026). The map draws no rings by itself (Roger, 19 Dec 2026: rings nobody asked for, and only the
// plants the counter saw, about 83 in 100 of the count). Each ring keeps the same size on the ground, about a
// plant's, so the plant shows inside it at every zoom. Further out than PLANT_RINGS_MINZOOM a ring would be a few
// pixels across, a dot: nothing is drawn there, and the field's count is in Fields.

/** A ring's radius on the ground, in metres. */
const RING_RADIUS_M = 0.08;
/** Metres in one screen pixel at zoom 0 at the equator (MapLibre's 512-pixel tiles); halved at each zoom step.
 * Away from the equator a pixel covers less ground, so rings are a little larger there (15% at 30 degrees). */
const METRES_PER_PIXEL_Z0 = 78_271.5;
const radiusAt = (zoom: number) => (RING_RADIUS_M * 2 ** zoom) / METRES_PER_PIXEL_Z0;

/** The zoom from which a ring is about 3 pixels across its radius: a circle, not a dot. */
export const PLANT_RINGS_MINZOOM = 22;

export function plantRingPaint(colour: string | ExpressionSpecification): CircleLayerSpecification['paint'] {
  return {
    'circle-color': colour,
    'circle-opacity': 0,
    'circle-radius': ['interpolate', ['exponential', 2], ['zoom'], 22, radiusAt(22), 26, radiusAt(26)],
    'circle-stroke-color': colour,
    'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 22, 1.2, 24, 2],
  };
}
