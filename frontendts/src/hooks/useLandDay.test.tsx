import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { Map as MLMap } from 'maplibre-gl';
import { act } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useHiddenLayers } from '@/hooks/useHiddenLayers';
import { LAND_ON_A_DAY, useLandDay } from '@/hooks/useLandDay';
import type { MapLayer } from '@/lib/types';
import { click, findButton, findText, mount, unmountAll } from '@/test/dom';

const answers = vi.hoisted(() => ({ asked: [] as string[], fails: false, waits: null as Promise<void> | null }));
vi.mock('@/lib/apiJson', () => ({
  getJson: async (url: string) => {
    answers.asked.push(url);
    const day = url.split('/days/')[1];
    if (!day) return { newest: '22 Dec', quick: [], days: [{ day: '2026-10-23', when: '23 Oct' }], note: '' };
    if (answers.waits) await answers.waits;
    if (answers.fails) throw new Error('The satellite could not be read just now.');
    return {
      day,
      geojson: { type: 'FeatureCollection', features: [] },
      layers: [{ id: `plants-${day}`, type: 'fill', source: 'land-on-a-day' }],
      fields: { a: '0.09' },
    };
  },
}));

afterEach(() => {
  unmountAll();
  localStorage.clear();
  answers.asked = [];
  answers.fails = false;
  answers.waits = null;
});

const PHOTO: MapLayer = { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] };
const land = (id: string, kind: string): MapLayer => ({
  id,
  name: kind,
  type: 'vector',
  metadata: { analysis_kind: kind, source_layer_id: 'photo' },
});
const LAYERS = [PHOTO, land('L1', 'satellite_plants'), land('L2', 'satellite_growth')];
// another farm on the same map, listed after
const SECOND: MapLayer = { ...land('M1', 'satellite_plants'), metadata: { analysis_kind: 'satellite_plants', source_layer_id: 'second' } };

/** A map that remembers its layers in their order. `slow`: it is still loading until `settle` is called. */
function fakeMap(slow = false) {
  let settled = !slow;
  const waiting: (() => void)[] = [];
  const layers = [
    { id: 'photo-raster', source: 'photo' },
    { id: 'plants-stored', source: 'L1' },
    { id: 'field-taps-line', source: 'field-taps' },
  ];
  const sources = new Set(['photo', 'L1', 'field-taps']);
  const map = {
    isStyleLoaded: () => settled,
    getStyle: () => ({ layers: [...layers] }),
    getSource: (id: string) => (sources.has(id) ? { setData: vi.fn() } : undefined),
    addSource: (id: string) => sources.add(id),
    removeSource: (id: string) => sources.delete(id),
    addLayer: (layer: { id: string; source: string }, before?: string) =>
      layers.splice(before ? layers.findIndex((one) => one.id === before) : layers.length, 0, layer),
    removeLayer: (id: string) =>
      layers.splice(
        layers.findIndex((one) => one.id === id),
        1,
      ),
    once: (_: string, then: () => void) => waiting.push(then),
    on: vi.fn(),
    off: vi.fn(),
  };
  const settle = () => {
    settled = true;
    for (const then of waiting.splice(0)) then();
  };
  return { map: map as unknown as MLMap, order: () => layers.map((layer) => layer.id), sources, settle };
}

function Screen({ map, layers = LAYERS }: { map: MLMap; layers?: MapLayer[] }) {
  const { hidden, land } = useHiddenLayers(layers);
  const day = useLandDay(map, layers, hidden, land);
  return (
    <>
      <p>{`Drawn: ${land.drawn('photo') ?? 'newest'} and ${land.drawn('second') ?? 'newest'}`}</p>
      <p>{`${day?.layerId} on ${day?.day ?? 'newest'}: ${day?.fields?.a ?? 'its own'} ${day?.problem ?? ''}`}</p>
      <button type="button" onClick={() => day?.choose('2026-10-23')}>
        October
      </button>
      <button type="button" onClick={() => day?.choose(null)}>
        Newest
      </button>
      <button type="button" onClick={() => day?.choose('2026-08-31')}>
        August
      </button>
      <button type="button" onClick={() => land.show('photo', 'satellite_growth')}>
        Growth
      </button>
      <button type="button" onClick={() => land.show('photo', 'satellite_plants')}>
        Plants
      </button>
      <button type="button" onClick={() => land.show('second', 'satellite_plants', '2026-08-31')}>
        Second in August
      </button>
      <button type="button" onClick={() => land.show('district:Karongi', 'satellite_plants', '2026-08-31')}>
        District in August
      </button>
    </>
  );
}

function open(slow = false, layers = LAYERS) {
  const drawn = fakeMap(slow);
  mount(
    <QueryClientProvider client={new QueryClient()}>
      <Screen map={drawn.map} layers={layers} />
    </QueryClientProvider>,
  );
  return drawn;
}

describe('a map of the land on a day a person chooses', () => {
  it('is drawn where the map’s own layer lies, under the fields, with their figures of that day', async () => {
    const { order, sources } = open();
    await findText('L1 on newest: its own');
    // the list alone is asked for: no day is read before one is chosen
    await vi.waitFor(() => expect(answers.asked).toEqual(['/api/layer/photo/land-maps/satellite_plants/days']));
    click(await findButton('October'));
    await findText('L1 on 2026-10-23: 0.09');
    await vi.waitFor(() => expect(order()).toEqual(['photo-raster', 'plants-2026-10-23', 'plants-stored', 'field-taps-line']));
    click(await findButton('Newest'));
    await findText('L1 on newest: its own');
    await vi.waitFor(() => expect(order()).toEqual(['photo-raster', 'plants-stored', 'field-taps-line']));
    expect(sources.has(LAND_ON_A_DAY)).toBe(false);
  });

  it('gives way to the newest when another map is shown, and nothing of it is kept for the next visit', async () => {
    open();
    click(await findButton('October'));
    await findText('L1 on 2026-10-23: 0.09');
    click(await findButton('Growth'));
    await findText('L2 on newest: its own');
    expect(JSON.stringify({ ...localStorage })).not.toContain('2026-10-23');
  });

  it('takes the place of the map’s own layer only once it is drawn, so the farm is never bare', async () => {
    const { settle, order } = open(true);
    click(await findButton('October'));
    await vi.waitFor(() => expect(answers.asked.at(-1)).toContain('/days/2026-10-23'));
    await act(() => new Promise((done) => setTimeout(done, 30)));
    await findText('L1 on newest: its own');
    act(settle);
    await findText('L1 on 2026-10-23: 0.09');
    expect(order()).toContain('plants-2026-10-23');
  });

  it('says why a day could not be read, and keeps the newest figures', async () => {
    answers.fails = true;
    const { order } = open();
    click(await findButton('October'));
    await findText('L1 on newest: its own The satellite could not be read just now.');
    expect(order()).toEqual(['photo-raster', 'plants-stored', 'field-taps-line']);
    await findText('Drawn: newest and newest'); // nor does the list of maps say an earlier date is on the map
  });

  it('with two farms on the map, draws the day on the farm it was asked for, one farm at a time', async () => {
    open(false, [...LAYERS, { ...PHOTO, id: 'second', name: 'The second farm' }, SECOND]);
    click(await findButton('October'));
    await findText('L1 on 2026-10-23: 0.09');
    click(await findButton('Second in August'));
    await findText('M1 on 2026-08-31: 0.09');
    await findText('Drawn: newest and 2026-08-31');
    expect(answers.asked.at(-1)).toBe('/api/layer/second/land-maps/satellite_plants/days/2026-08-31');
  });

  it('of a district shows the farm’s map no more, and asks for the days of its own layer', async () => {
    const district: MapLayer = { ...SECOND, id: 'D1', metadata: { ...SECOND.metadata, source_layer_id: 'district:Karongi' } };
    open(false, [...LAYERS, district]);
    await findText('L1 on newest: its own'); // the farm's, until the district is asked for
    click(await findButton('District in August'));
    await findText('D1 on 2026-08-31: 0.09');
    expect(answers.asked.at(-1)).toBe('/api/layer/D1/land-maps/satellite_plants/days/2026-08-31');
    click(await findButton('Plants'));
    await findText('L1 on newest: its own');
  });

  it('forgets the day of a map that was left, also before the map has settled', async () => {
    const { settle } = open();
    click(await findButton('October'));
    await findText('L1 on 2026-10-23: 0.09');
    settle(); // nothing waits yet
    click(await findButton('Growth'));
    await findText('L2 on newest: its own');
    click(await findButton('Plants'));
    await findText('L1 on newest: its own');
    await findText('Drawn: newest and newest');
  });

  it('never shows a day looked at before while another is read', async () => {
    const { order } = open();
    click(await findButton('October'));
    await findText('L1 on 2026-10-23: 0.09');
    click(await findButton('Newest'));
    await findText('L1 on newest: its own');
    let arrive: () => void = vi.fn();
    answers.waits = new Promise((done) => {
      arrive = done;
    });
    click(await findButton('August'));
    await vi.waitFor(() => expect(answers.asked.at(-1)).toContain('/days/2026-08-31'));
    await act(() => new Promise((done) => setTimeout(done, 30)));
    await findText('L1 on newest: its own');
    expect(order()).toEqual(['photo-raster', 'plants-stored', 'field-taps-line']);
    arrive();
    await findText('L1 on 2026-08-31: 0.09');
  });
});
