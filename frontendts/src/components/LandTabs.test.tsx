import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { useMemo } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type LayerLegend, MapLegends } from '@/components/MapLegends';
import { useHiddenLayers } from '@/hooks/useHiddenLayers';
import { LAND_ON_A_DAY, type LandDay } from '@/hooks/useLandDay';
import { MayEdit } from '@/lib/mayEdit';
import type { MapData, MapLayer } from '@/lib/types';
import { byButton, click, findButton, mount, unmountAll, unnamedControls } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

const COLOURS = ['#e4dccb', '#cdb99a', '#b18f68', '#8a6443', '#5f3f29'];
const SLOPE: LayerLegend = {
  title: 'Slope',
  name: 'Slope',
  items: COLOURS.map((color) => ({ label: color, color })),
  scene: 'slope',
  levels: [
    { name: 'Gentle', to: 0.4 },
    { name: 'Steep', to: 1 },
  ],
  level: 1,
  word: 'Steep slope',
  value: '18%',
  use: 'How steep the ground is.',
  scale: {
    colors: COLOURS,
    low: 0,
    high: 5,
    low_word: 'flat',
    high_word: 'steep',
    mark: { at: 2.2, says: 'A typical place here reads 18%.' },
  },
};
const mapWith = (source: string, legend: LayerLegend = SLOPE) =>
  ({
    getStyle: () => ({ layers: [{ id: 'one', source, metadata: { 'mundi:legend': legend } }] }),
    getLayoutProperty: () => 'visible',
    on: vi.fn(),
    off: vi.fn(),
  }) as unknown as MLMap;
const row = (key: string, kind: string, name: string, more: object = {}) => ({
  key,
  kind,
  name,
  says: name,
  ready: true,
  colours: COLOURS,
  word: 'Thick plants',
  figure: '0.63',
  at: 0.8,
  ...more,
});
const layer = (id: string, kind: string, land: string): MapLayer => ({
  id,
  name: id,
  type: 'vector',
  metadata: { analysis_kind: kind, source_layer_id: land },
});

let hidden: string[] = [];
function Screen({ land, layers, past }: { land: string; layers: MapLayer[]; past?: LayerLegend }) {
  const shown = useHiddenLayers(layers);
  hidden = shown.hidden;
  const on = layers.find((one) => !shown.hidden.includes(one.id))?.id ?? '';
  const map = useMemo(() => (past ? mapWith(LAND_ON_A_DAY, past) : mapWith(on)), [on, past]);
  const dates: LandDay = {
    layerId: on,
    photo: land,
    kind: on,
    days: undefined,
    day: past ? '2026-11-29' : null,
    choose: vi.fn(),
    isNew: false,
    reading: false,
    problem: null,
    fields: null,
  };
  return (
    <MayEdit.Provider value={true}>
      <MapLegends
        map={map}
        dates={dates}
        lands={{ map: { map_id: 'M1', project_id: 'P1', layers, changelog: [] } as MapData, land: shown.land, onAdded: vi.fn() }}
      />
    </MayEdit.Provider>
  );
}
const answers = (rows: object[]) => {
  fetchMock.mockImplementation(async (_, init) =>
    init?.method === 'POST'
      ? new Response(JSON.stringify({ layer_id: 'Lnew', kind: 'satellite_leaf_water' }))
      : new Response(JSON.stringify({ maps: rows })),
  );
};

afterEach(() => {
  unmountAll();
  localStorage.clear();
  fetchMock.mockReset();
  window.innerWidth = 1024;
});

describe('the other maps of the land, in the key of the one that shows', () => {
  // seen on 2026-12-24: a slope has no days to choose from, and its card on a computer lost the way back to the plants
  it.each([390, 1280])('are there under the slope too, and one tap shows another (%i px)', async (width) => {
    window.innerWidth = width;
    answers([row('plants', 'satellite_plants', 'Plants'), row('slope', 'land_slope', 'Slope', { word: 'Steep slope', figure: '18%' })]);
    mount(<Screen land="photo" layers={[layer('Lplants', 'satellite_plants', 'photo'), layer('Lslope', 'land_slope', 'photo')]} />);
    click(await findButton('Slope: Steep slope, 18%'));
    await vi.waitFor(() => expect(hidden).toEqual(['Lplants']));
    expect(byButton('Slope: Steep slope, 18%')?.getAttribute('aria-pressed')).toBe('true');
    click(await findButton('Plants: Thick plants, 0.63')); // the way back
    await vi.waitFor(() => expect(hidden).toEqual(['Lslope']));
    expect(unnamedControls()).toEqual([]);
  });

  // Roger changed 22 Dec to 29 Nov on 2026-12-24: the key said "Green plants 0.36" over a small drawing that still said "Thick plants, 0.63"
  it('draw the one that shows as it was on the day chosen, and the others as they are now', async () => {
    answers([
      row('plants', 'satellite_plants', 'Plants'),
      row('growth', 'satellite_growth', 'Growth', { word: 'Greener', figure: '+0.24' }),
    ]);
    const past: LayerLegend = { ...SLOPE, scene: 'plants', word: 'Green plants', value: '0.36', when: '29 Nov 2026' };
    mount(
      <Screen
        land="photo"
        layers={[layer('Lplants', 'satellite_plants', 'photo'), layer('Lgrowth', 'satellite_growth', 'photo')]}
        past={past}
      />,
    );
    await findButton('Plants: Green plants, 0.36');
    expect(byButton('Growth: Greener, +0.24')).not.toBeNull();
    expect(byButton(/0\.63/)).toBeNull();
  });

  it('of a place of the country are asked for by the place’s own layer, and leave out what cannot be shown', async () => {
    const place = 'sector:Ngoma:Mugesera';
    answers([
      row('plants', 'satellite_plants', 'Plants'),
      row('leaf_water', 'satellite_leaf_water', 'Leaf water', {
        ready: false,
        making: true,
        word: undefined,
        figure: undefined,
        at: undefined,
      }),
      row('soil_moisture', 'satellite_soil_moisture', 'Soil moisture', { ready: false, cannot: 'Not now.' }),
    ]);
    mount(<Screen land={place} layers={[layer('Lplace', 'satellite_plants', place)]} />);
    await findButton('Plants: Thick plants, 0.63');
    expect(String(fetchMock.mock.calls[0][0])).toBe('/api/layer/Lplace/land-maps');
    expect((byButton('Leaf water') as HTMLButtonElement).disabled).toBe(false); // still being read: who taps it waits seconds, not minutes
    expect(byButton(/Soil moisture/)).toBeNull();
  });
});
