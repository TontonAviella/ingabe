import type { Map as MLMap } from 'maplibre-gl';
import { afterEach, expect, it, vi } from 'vitest';
import { PICKED_COLOUR, usePickedDot } from '@/hooks/useOutlines';
import { mount, unmountAll } from '@/test/dom';

/** A map that remembers what it was last given to draw, and what it draws over the rest. */
function fakeMap() {
  let drawn: GeoJSON.FeatureCollection | undefined;
  const layers = ['field-taps-line'];
  const map = {
    isStyleLoaded: () => true,
    getSource: () => drawn && { setData: (next: GeoJSON.FeatureCollection) => (drawn = next) },
    addSource: (_: string, source: { data: GeoJSON.FeatureCollection }) => (drawn = source.data),
    addLayer: ({ id }: { id: string }) => layers.unshift(id), // under a field's line, as when the field came after it
    getLayer: (id: string) => layers.includes(id),
    moveLayer: (id: string) => layers.push(...layers.splice(layers.indexOf(id), 1)),
    once: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
  };
  return { map: map as unknown as MLMap, drawn: () => drawn?.features, top: () => layers[layers.length - 1] };
}

const thing = (geometry: GeoJSON.Geometry): GeoJSON.Feature => ({ type: 'Feature', properties: { filename: 'a.jpg' }, geometry });
const DOT = thing({ type: 'Point', coordinates: [29.5, -2.2] });
const LINE = thing({
  type: 'LineString',
  coordinates: [
    [29.5, -2.2],
    [29.6, -2.2],
  ],
});

function Marked({ map, thing }: { map: MLMap; thing: GeoJSON.Feature | null }) {
  usePickedDot(map, thing);
  return null;
}

afterEach(unmountAll);

it('marks the dot whose card is open in the colour of what is picked, and nothing else', async () => {
  const { map, drawn, top } = fakeMap();
  mount(<Marked map={map} thing={DOT} />);
  await vi.waitFor(() => expect(drawn()?.map((f) => [f.geometry, f.properties?.colour])).toEqual([[DOT.geometry, PICKED_COLOUR]]));
  await vi.waitFor(() => expect(top()).toBe('picked-dot-taps')); // over the line of a field it lies on
  unmountAll(); // its card is closed
  expect(drawn()).toEqual([]);
  const other = fakeMap();
  mount(<Marked map={other.map} thing={LINE} />); // a line is lit by its own layer
  await vi.waitFor(() => expect(other.drawn()).toEqual([]));
});
