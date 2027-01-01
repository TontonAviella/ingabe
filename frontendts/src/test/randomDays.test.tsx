import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { Map as MLMap } from 'maplibre-gl';
import { act } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { useHiddenLayers } from '@/hooks/useHiddenLayers';
import { LAND_ON_A_DAY, useLandDay } from '@/hooks/useLandDay';
import type { MapLayer } from '@/lib/types';
import { click, findButton, mount, unmountAll } from '@/test/dom';

// The figure, its date and the map are always of one day, however fast somebody changes the day and however late, or not at
// all, an answer comes.

const world = vi.hoisted(() => ({ next: (_: number): number => 0 }));
vi.mock('@/lib/apiJson', () => ({
  getJson: async (url: string) => {
    const day = url.split('/days/')[1];
    if (!day) return { newest: '22 Dec', quick: [], days: [], note: '' };
    const of = `${url.includes('growth') ? 'L1' : 'L0'} ${day}`; // the map of the land and the day it is asked for
    await new Promise((done) => setTimeout(done, world.next(4)));
    if (world.next(6) === 0) throw new Error('The satellite could not be read just now.');
    return {
      day,
      geojson: { type: 'FeatureCollection', features: [], of },
      layers: [{ id: `plants-${of}`, type: 'fill', source: 'land-on-a-day' }],
      fields: { a: of },
    };
  },
}));

function dice(seed: number) {
  let a = seed;
  return (n: number) => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) % n;
  };
}

afterEach(() => {
  unmountAll();
  localStorage.clear();
});

const DAYS = ['2026-10-23', '2026-08-31', '2026-06-12', '2026-05-03'];
const KINDS = ['satellite_plants', 'satellite_growth'];
const LAYERS: MapLayer[] = [
  { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] },
  ...KINDS.map(
    (kind, n): MapLayer => ({
      id: `L${n}`,
      name: kind,
      type: 'vector',
      metadata: { analysis_kind: kind, source_layer_id: 'photo' },
    }),
  ),
];

function fakeMap() {
  const layers: { id: string; source: string }[] = [{ id: 'photo-raster', source: 'photo' }];
  const sources = new Map<string, { of?: string }>();
  const map = {
    isStyleLoaded: () => true,
    getStyle: () => ({ layers: [...layers] }),
    getSource: (id: string) => (sources.has(id) ? { setData: (data: { of?: string }) => sources.set(id, data) } : undefined),
    addSource: (id: string, source: { data: { of?: string } }) => sources.set(id, source.data),
    removeSource: (id: string) => sources.delete(id),
    addLayer: (layer: { id: string; source: string }) => layers.push(layer),
    removeLayer: (id: string) =>
      layers.splice(
        layers.findIndex((one) => one.id === id),
        1,
      ),
    once: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
  };
  return {
    map: map as unknown as MLMap,
    drawn: () => sources.get(LAND_ON_A_DAY)?.of ?? null,
    styled: () => layers.filter((one) => one.source === LAND_ON_A_DAY).map((one) => one.id.replace('plants-', '')),
  };
}

const seen = { says: null as { layer: string; day: string | null; figure: string | null; reading: boolean } | null };

function Screen({ map }: { map: MLMap }) {
  const { hidden, land } = useHiddenLayers(LAYERS);
  const day = useLandDay(map, LAYERS, hidden, land);
  seen.says = day && { layer: day.layerId, day: day.day, figure: day.fields?.a ?? null, reading: day.reading };
  return (
    <>
      {DAYS.map((one) => (
        <button key={one} type="button" onClick={() => day?.choose(one)}>
          {one}
        </button>
      ))}
      <button type="button" onClick={() => day?.choose(null)}>
        newest
      </button>
      {KINDS.map((kind) => (
        <button key={kind} type="button" onClick={() => land.show('photo', kind)}>
          {kind}
        </button>
      ))}
    </>
  );
}

it.each([1, 2, 3, 4, 5, 6, 7, 8])('the figure, its day and the map are always of one day (%i)', async (seed) => {
  const next = dice(seed);
  world.next = next;
  const { map, drawn, styled } = fakeMap();
  const client = new QueryClient();
  mount(
    <QueryClientProvider client={client}>
      <Screen map={map} />
    </QueryClientProvider>,
  );
  const names = [...DAYS, 'newest', ...KINDS];
  let asked: string | null = null;
  let onADay = 0;
  const together = () => {
    const says = seen.says;
    const expected = says?.day ? `${says.layer} ${says.day}` : null;
    expect(says?.figure ?? null).toBe(expected);
    expect(drawn()).toBe(expected);
    expect(styled()).toEqual(expected ? [expected] : []);
    if (expected) onADay++;
  };
  for (let step = 0; step < 150; step++) {
    const name = names[next(names.length)];
    await act(async () => click(await findButton(name)));
    if (DAYS.includes(name)) asked = name;
    if (name === 'newest') asked = null;
    together();
    if (next(3) === 0) await act(async () => new Promise((done) => setTimeout(done, next(6))));
    together();
  }
  await act(async () => new Promise((done) => setTimeout(done, 30)));
  together();
  // the last day somebody asked for is the one they get, unless it could not be read
  if (seen.says?.day) expect(seen.says.day).toBe(asked);
  expect(onADay).toBeGreaterThan(20);
});
