import type { MapGeoJSONFeature, Map as MLMap } from 'maplibre-gl';
import { describe, expect, it, vi } from 'vitest';
import { drawnAtZoom, light, photosUnder, smallThingAt, tappedThing } from './tappedFeature';

const hexagon = (size: number, minzoom?: number, maxzoom?: number) => ({ size, layer: { minzoom, maxzoom } });

describe('drawnAtZoom', () => {
  // the plants layer of the satellite view: three hexagon sizes, one drawn at a time
  const wide = hexagon(10, undefined, 15);
  const middle = hexagon(11, 15, 16.5);
  const small = hexagon(12, 16.5);

  it('keeps only the hexagon size the map is drawing', () => {
    // at 16.2 the zoom-16 tile already holds the small hexagons, and the map answers a tap with them first
    expect(drawnAtZoom([small, middle], 16.2)).toEqual([middle]);
    expect(drawnAtZoom([small, middle], 16.5)).toEqual([small]);
    expect(drawnAtZoom([middle, wide], 14.9)).toEqual([wide]);
    expect(drawnAtZoom([middle, wide], 15)).toEqual([middle]);
  });

  it('keeps layers with no zoom range and the order the map gave', () => {
    const always = hexagon(0);
    expect(drawnAtZoom([always, small, middle, wide], 3)).toEqual([always, wide]);
    expect(drawnAtZoom([middle, always], 16)).toEqual([middle, always]);
  });
});

describe('one tap opens one card', () => {
  const at = { x: 100, y: 100 };
  const thing = (source: string, type: string) => ({ source, layer: { id: source }, geometry: { type } });
  const dot = thing('LphotosAAAAA', 'Point');
  const shape = thing('LshapesAAAAA', 'Polygon');
  const plot = { source: 'drone-card-overlay', layer: { id: 'drone-card-fill' }, geometry: { type: 'Polygon' } };
  /** A map on which these things lie under the tap, topmost first. */
  const map = (...under: (typeof dot)[]) =>
    ({
      getZoom: () => 18,
      getLayer: (id: string) => id === 'drone-card-fill',
      queryRenderedFeatures: (_: unknown, asked?: { layers: string[] }) => under.filter((f) => !asked || asked.layers.includes(f.layer.id)),
    }) as unknown as MLMap;
  const LAND = ['drone-card-fill', 'field-taps-fill'];

  it("a photo's dot comes before the plot it lies on", () => {
    expect(smallThingAt(map(plot, dot), at)).toBe(dot);
    expect(tappedThing(map(plot, dot), at, LAND)).toBe(dot);
  });

  it('the figure written on a hexagon is the hexagon, so the plot under it still opens', () => {
    const figure = { ...thing('LhexagonAAAA', 'Point'), properties: { h3_resolution: 12, reading: '0.64' } };
    expect(smallThingAt(map(figure, plot), at)).toBeNull();
    expect(tappedThing(map(figure, plot), at, LAND)).toBeNull();
    expect(tappedThing(map(figure), at, LAND)).toBe(figure); // where no field lies, its hexagon's card
  });

  it('a plot with a card of its own comes before a shape of another layer', () => {
    expect(smallThingAt(map(plot, shape), at)).toBeNull();
    expect(tappedThing(map(plot, shape), at, LAND)).toBeNull(); // the plot's own card opens
    expect(tappedThing(map(shape), at, LAND)).toBe(shape);
    expect(tappedThing(map(), at, LAND)).toBeNull();
  });
});

describe('photos on one spot', () => {
  const photo = (source: string, letter: string, taken_at?: string) => ({
    source,
    layer: { id: source },
    geometry: { type: 'Point' },
    properties: { sha256: letter.repeat(64), photo_key: 'k', taken_at },
  });
  const map = (...under: object[]) => ({ getZoom: () => 18, queryRenderedFeatures: () => under }) as unknown as MLMap;
  const at = { x: 100, y: 100 };

  it('are all found under the tap, each once, in the order they were taken', () => {
    const later = photo('LphotosAAAAA', 'b', '2026-10-09T09:30:43+02:00');
    const first = photo('LphotosAAAAA', 'a', '2026-10-09T09:30:22+02:00');
    const alone = photo('LphotosBBBBB', 'c', '2026-10-09T09:31:07+02:00'); // added by itself: a layer of its own
    const place = { source: 'LplacesAAAAA', layer: { id: 'x' }, geometry: { type: 'Point' }, properties: { name: 'Well' } };
    expect(photosUnder(map(later, alone, place, later, first), at)).toEqual([first, later, alone]);
    expect(photosUnder(map(place), at)).toEqual([]);
  });
});

// The live site, 2026-12-28: every tap on a satellite's hexagon said "Part of the map did not load", on a whole map.
describe('the thing whose card is open is lit', () => {
  const setFeatureState = vi.fn();
  const map = { getSource: (id: string) => (id === 'LhexagonAAAA' ? {} : undefined), setFeatureState } as unknown as MLMap;
  const thing = (source: string, id?: number) => ({ source, sourceLayer: 'reprojectedfgb', id }) as unknown as MapGeoJSONFeature;

  it('by its id, 0 as well', () => {
    light(map, thing('LhexagonAAAA', 0), true);
    expect(setFeatureState).toHaveBeenCalledExactlyOnceWith(
      { source: 'LhexagonAAAA', sourceLayer: 'reprojectedfgb', id: 0 },
      { selected: true },
    );
  });

  it('or left as it is where it has no id, or its layer has left the map', () => {
    setFeatureState.mockClear();
    light(map, thing('LhexagonAAAA'), true);
    light(map, thing('LdeletedAAAA', 7), false);
    expect(setFeatureState).not.toHaveBeenCalled();
  });
});
