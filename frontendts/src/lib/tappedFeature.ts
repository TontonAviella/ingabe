import type { MapGeoJSONFeature, Map as MLMap, PointLike } from 'maplibre-gl';
import { inspectionPhotoUrl } from '@/lib/inspectionPhoto';

/**
 * The features under a tap that the map is drawing at this zoom, topmost first.
 *
 * queryRenderedFeatures also returns features of layers whose zoom range the map is outside of: a tile holds every
 * layer that starts by its own whole zoom, so a layer starting at 16.5 is in the zoom-16 tile and answers a tap at
 * 16.2, where it is not drawn. Hexagon layers hold one hexagon size per zoom range; without this a tap could open
 * a hexagon of a size that is not on the screen.
 */
export function drawnAtZoom<T extends { layer: { minzoom?: number; maxzoom?: number } }>(features: T[], zoom: number): T[] {
  return features.filter((f) => (f.layer.minzoom ?? 0) <= zoom && zoom < (f.layer.maxzoom ?? Number.POSITIVE_INFINITY));
}

type Point = { x: number; y: number };

// A tap reaches a little around itself, so that a dot is not missed by a finger's width, nor a shape drawn as a line only.
const REACH_PX = 5;

/** The things of the reader's own layers (their ids: L and eleven signs) drawn where the map was tapped, topmost first. */
function layerThings(map: MLMap, { x, y }: Point): MapGeoJSONFeature[] {
  const near: [PointLike, PointLike] = [
    [x - REACH_PX, y - REACH_PX],
    [x + REACH_PX, y + REACH_PX],
  ];
  const own = map.queryRenderedFeatures(near).filter((f) => typeof f.source === 'string' && /^L.{11}$/.test(f.source));
  return own.length ? drawnAtZoom(own, map.getZoom()) : own;
}

/** The small thing a tap was aimed at: a photo's dot, a place, a line. It comes before the land it lies on, so whoever
 * opens a card for a piece of land asks this first: one tap opens one card. */
export function smallThingAt(map: MLMap, point: Point): MapGeoJSONFeature | null {
  // the figure written on a hexagon belongs to the hexagon: a field under it still opens
  return layerThings(map, point).find((f) => !f.geometry.type.endsWith('Polygon') && f.properties?.h3_resolution === undefined) ?? null;
}

/** What a tap is about among the reader's layers: the small thing aimed at, else a layer's shape, unless a piece of land
 * with a card of its own (drawn in one of `land`'s layers) lies there. */
export function tappedThing(map: MLMap, point: Point, land: string[]): MapGeoJSONFeature | null {
  const small = smallThingAt(map, point);
  if (small) return small;
  const layers = land.filter((id) => map.getLayer(id));
  if (layers.length && map.queryRenderedFeatures([point.x, point.y], { layers }).length) return null;
  return layerThings(map, point)[0] ?? null;
}

/** Marks a thing as the one whose card is open, for the styles that light it. MapLibre finds it by its id: a thing without
 * one (a satellite's hexagon), or whose layer has left the map, can't be lit, and asking for it is reported as a part of the
 * map that did not load, on a map where nothing is missing. */
export function light(map: MLMap, { source, sourceLayer, id }: MapGeoJSONFeature, selected: boolean) {
  if (id === undefined || !map.getSource(source)) return;
  map.setFeatureState({ source, sourceLayer, id }, { selected });
}

/** Every photo whose dot lies under the tap, in the order they were taken: photos of one plant stand on one spot, and
 * only the topmost could be opened. */
export function photosUnder(map: MLMap, point: Point): MapGeoJSONFeature[] {
  const byPhoto = new Map<unknown, MapGeoJSONFeature>(); // a dot can be drawn, and so found, more than once
  for (const f of layerThings(map, point)) {
    const url = inspectionPhotoUrl(f.source, f.properties);
    if (url && !byPhoto.has(url)) byPhoto.set(url, f);
  }
  const taken = (f: MapGeoJSONFeature) => String(f.properties?.taken_at ?? '');
  return [...byPhoto.values()].sort((a, b) => taken(a).localeCompare(taken(b)));
}
