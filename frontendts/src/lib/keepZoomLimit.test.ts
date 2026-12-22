import type { Map as MLMap } from 'maplibre-gl';
import { describe, expect, it } from 'vitest';
import { keepZoomLimit } from './keepZoomLimit';

describe('fitting the map to a box', () => {
  /** A map that answers as MapLibre does on the globe: the zoom that fits, whatever limit was asked for. */
  const globe = (zoom: number | null) => {
    const map = { cameraForBounds: () => (zoom === null ? undefined : { center: [30, -2], zoom, bearing: 0 }) } as unknown as MLMap;
    keepZoomLimit(map);
    return (maxZoom?: number) => map.cameraForBounds([30, -2, 30, -2], { maxZoom });
  };

  it('goes no closer than was asked', () => {
    expect(globe(24)(20)).toEqual({ center: [30, -2], zoom: 20, bearing: 0 });
    expect(globe(17.5)(20)?.zoom).toBe(17.5);
    expect(globe(24)()?.zoom).toBe(24); // nobody asked for a limit
    expect(globe(null)(20)).toBeUndefined(); // it does not fit at all: the caller decides
  });
});
