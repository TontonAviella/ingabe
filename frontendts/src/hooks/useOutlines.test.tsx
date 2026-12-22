import type { Map as MLMap } from 'maplibre-gl';
import { act, useState } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { PICKED_COLOUR, useOutlines, usePickedDot } from '@/hooks/useOutlines';
import { mount, unmountAll } from '@/test/dom';

/** A map that remembers what it was last given to draw, and what it draws over the rest. */
function fakeMap() {
  let drawn: GeoJSON.FeatureCollection | undefined;
  let times = 0;
  const layers = ['field-taps-line'];
  const setData = (next: GeoJSON.FeatureCollection) => {
    times++;
    drawn = next;
  };
  const map = {
    isStyleLoaded: () => true,
    getSource: () => drawn && { setData },
    addSource: (_: string, source: { data: GeoJSON.FeatureCollection }) => (drawn = source.data),
    addLayer: ({ id }: { id: string }) => layers.unshift(id), // under a field's line, as when the field came after it
    getLayer: (id: string) => layers.includes(id),
    moveLayer: (id: string) => layers.push(...layers.splice(layers.indexOf(id), 1)),
    once: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
  };
  return { map: map as unknown as MLMap, drawn: () => drawn?.features, times: () => times, top: () => layers[layers.length - 1] };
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

// Each time the map is given outlines it draws everything again, and the screen follows the map: given a fresh copy of the
// same ones by every small change, a map nobody touched drew itself 60 times a second (the live site, 2026-12-22).
it('gives the map its outlines again only when they are others', async () => {
  const { map, drawn, times } = fakeMap();
  let again: () => void = vi.fn();
  let name = 'Plot 1';
  function Field() {
    const [, turn] = useState(0);
    again = () => turn((n) => n + 1);
    useOutlines(map, 'field-taps', { type: 'FeatureCollection', features: [{ ...DOT, properties: { label: name } }] });
    return null;
  }
  mount(<Field />);
  await vi.waitFor(() => expect(drawn()?.[0].properties).toEqual({ label: 'Plot 1' }));
  const first = times();
  for (let i = 0; i < 5; i++) act(again);
  expect(times()).toBe(first);
  name = 'Plot 2';
  act(again);
  expect(drawn()?.[0].properties).toEqual({ label: 'Plot 2' });
  expect(times()).toBe(first + 1);
});
