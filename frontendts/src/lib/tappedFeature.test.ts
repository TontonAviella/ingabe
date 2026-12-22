import type { Map as MLMap } from 'maplibre-gl';
import { describe, expect, it } from 'vitest';
import { drawnAtZoom, smallThingAt, tappedThing } from './tappedFeature';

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

  it('a plot with a card of its own comes before a shape of another layer', () => {
    expect(smallThingAt(map(plot, shape), at)).toBeNull();
    expect(tappedThing(map(plot, shape), at, LAND)).toBeNull(); // the plot's own card opens
    expect(tappedThing(map(shape), at, LAND)).toBe(shape);
    expect(tappedThing(map(), at, LAND)).toBeNull();
  });
});
