import { apiFetch } from '@mundi/ee';
import { act, useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LandMaps } from '@/components/LandMaps';
import { type LandChoice, useHiddenLayers } from '@/hooks/useHiddenLayers';
import { MayEdit } from '@/lib/mayEdit';
import type { MapData, MapLayer } from '@/lib/types';
import { byButton, click, findButton, findBy, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

const photo: MapLayer = { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] };
const land = (kind: string): MapLayer => ({
  id: `L-${kind}`,
  name: kind,
  type: 'vector',
  metadata: { analysis_kind: kind, source_layer_id: 'photo' },
});
const row = (key: string, kind: string, name: string, more: object = {}) => ({
  key,
  kind,
  name,
  says: `${name} here`,
  ready: true,
  colours: ['#e8dfc8', '#2c6540'],
  ...more,
});
const ROWS = [
  row('plants', 'satellite_plants', 'Plants'),
  row('growth', 'satellite_growth', 'Growth'),
  row('slope', 'land_slope', 'Slope', { ready: false, making: true }),
];

let sent: unknown[] = [];
let hidden: string[] = [];
let chooseDay: LandChoice['choose'];
let drew: LandChoice['choose'];

/** The list on a map that gets a layer when the server says it has it, as the app does. */
function Screen({ start, mayEdit = true }: { start: MapLayer[]; mayEdit?: boolean }) {
  const [layers, setLayers] = useState(start);
  const shown = useHiddenLayers(layers);
  hidden = shown.hidden;
  drew = shown.land.drew;
  chooseDay = shown.land.choose;
  return (
    <MayEdit.Provider value={mayEdit}>
      <LandMaps
        map={{ map_id: 'M1', project_id: 'P1', layers, changelog: [] } as MapData}
        land={shown.land}
        onAdded={() => setLayers([...layers, land('satellite_growth')])}
        view={null}
      />
    </MayEdit.Provider>
  );
}

beforeEach(() => {
  localStorage.clear();
  sent = [];
  fetchMock.mockImplementation(async (input, init) => {
    if (init?.method === 'POST') {
      sent.push([String(input), JSON.parse(String(init.body))]);
      return new Response(JSON.stringify({ layer_id: 'L-satellite_growth', kind: 'satellite_growth' }));
    }
    return new Response(JSON.stringify({ maps: ROWS }));
  });
});
afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
});

const pressed = (name: RegExp, want: boolean) =>
  findBy(() => (byButton(name)?.getAttribute('aria-pressed') === String(want) ? true : null), `${name} pressed: ${want}`);

describe('the satellite’s maps of the land', () => {
  it('does not say the newest day of a map that shows an earlier one', async () => {
    mount(<Screen start={[photo, land('satellite_plants'), land('satellite_growth')]} />);
    await findButton(/Plants here/);
    act(() => chooseDay('photo', '2026-10-23'));
    expect(byButton(/Plants here/)).not.toBeNull(); // chosen, not yet drawn: the newest still shows
    act(() => drew('photo', '2026-10-23'));
    await findButton(/^Plants.*An earlier date is on the map/);
    expect(byButton(/Growth here/)).not.toBeNull();
    act(() => drew('photo', null));
    await findButton(/Plants here/);
  });

  it('puts one on the map at a tap, in place of the one that showed', async () => {
    mount(<Screen start={[photo, land('satellite_plants')]} />);
    await pressed(/^Plants/, true);
    click(await findButton(/^Growth/));
    await pressed(/^Growth/, true);
    expect(sent).toEqual([['/api/maps/M1/land-maps', { layer_id: 'photo', key: 'growth' }]]);
    await pressed(/^Growth/, true);
    await pressed(/^Plants/, false);
    expect(hidden).toEqual(['L-satellite_plants']);
  });

  it('asks for the list again once a map was put on: read anew, its figure can have changed', async () => {
    await mount(<Screen start={[photo, land('satellite_plants')]} />);
    await findButton(/^Growth/);
    const lists = () => fetchMock.mock.calls.filter(([url, init]) => /land-maps$/.test(String(url)) && init?.method !== 'POST').length;
    const before = lists();
    await click(await findButton(/^Growth/));
    await findBy(() => (lists() > before ? true : null), 'the list asked for again');
  });

  it('shows one that is on the map with no request, and puts it away at a second tap', async () => {
    mount(<Screen start={[photo, land('satellite_plants'), land('satellite_growth')]} />);
    click(await findButton(/^Growth/));
    await pressed(/^Growth/, true);
    click(await findButton(/^Growth/));
    await pressed(/^Growth/, false);
    expect(hidden).toEqual(['L-satellite_plants', 'L-satellite_growth']);
    expect(sent).toEqual([]);
  });

  it('says of one that is still being read that it is, and it cannot be tapped', async () => {
    mount(<Screen start={[photo]} />);
    const slope = (await findButton(/^Slope/)) as HTMLButtonElement;
    expect(slope.disabled).toBe(true);
    expect(slope.textContent).toContain('Being read from the satellite');
  });

  it('leaves the maps that are there to switch when the list cannot be had', async () => {
    fetchMock.mockImplementation(async () => new Response('{}', { status: 500 }));
    mount(<Screen start={[photo, { ...land('satellite_plants'), name: 'Plants (NDVI) - Murambi' }]} />);
    click(await findButton(/^Plants \(NDVI\)$/));
    await pressed(/^Plants/, false);
    expect(hidden).toEqual(['L-satellite_plants']);
  });

  it('gives who may only look the maps someone put on', async () => {
    mount(<Screen start={[photo, land('satellite_plants')]} mayEdit={false} />);
    await findButton(/^Plants/);
    expect(document.querySelectorAll('button[aria-pressed]')).toHaveLength(1);
  });
});
