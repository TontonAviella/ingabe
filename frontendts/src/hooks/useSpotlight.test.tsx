import type { Map as MLMap } from 'maplibre-gl';
import { afterEach, expect, it, vi } from 'vitest';
import { allBut, useSpotlight } from '@/hooks/useSpotlight';
import { mount, unmountAll } from '@/test/dom';

const ring = (west: number) => [
  [west, -2],
  [west + 1, -2],
  [west + 1, -1],
  [west, -2],
];

afterEach(unmountAll);

it('makes everything dark but the land, each of its pieces, and dark again where the land has a hole', () => {
  const [one] = allBut({ type: 'Polygon', coordinates: [ring(30), ring(30.2)] }).features;
  const [[world, land], hole] = (one.geometry as GeoJSON.MultiPolygon).coordinates;
  expect([land, hole]).toEqual([ring(30), [ring(30.2)]]);
  expect(world[0]).toEqual([-180, -85]);
  const [two] = allBut({ type: 'MultiPolygon', coordinates: [[ring(30)], [ring(32)]] }).features;
  expect((two.geometry as GeoJSON.MultiPolygon).coordinates[0].slice(1)).toEqual([ring(30), ring(32)]);
});

it("lies under the field's own line, and the map is light again when the field closes", async () => {
  let drawn: GeoJSON.FeatureCollection | undefined;
  const addLayer = vi.fn();
  const map = {
    style: {},
    isStyleLoaded: () => false, // pictures of the map are still coming
    getSource: () => drawn && { setData: (next: GeoJSON.FeatureCollection) => (drawn = next) },
    addSource: (_: string, { data }: { data: GeoJSON.FeatureCollection }) => (drawn = data),
    getLayer: () => true,
    addLayer,
    moveLayer: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
  } as unknown as MLMap;
  function Open({ land }: { land: GeoJSON.Polygon | null }) {
    useSpotlight(map, land, 'the-line');
    return null;
  }
  mount(<Open land={null} />);
  expect(drawn).toBeUndefined(); // nothing is put on a map where no field is open
  mount(<Open land={{ type: 'Polygon', coordinates: [ring(30)] }} />);
  await vi.waitFor(() => expect(drawn?.features).toHaveLength(1));
  expect(addLayer.mock.calls[0][1]).toBe('the-line');
  unmountAll();
  expect(drawn?.features).toEqual([]);
});
