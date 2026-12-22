import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DroneCards } from '@/components/DroneCards';
import { MapDrawer, MapDrawerProvider, ToolSlot, useMapDrawer } from '@/components/MapDrawer';
import type { MapLayer } from '@/lib/types';
import { byButton, click, findButton, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

const PHOTO: MapLayer = { id: 'L1', name: 'Murambi field map', type: 'raster' };
const BOUNDS: [number, number, number, number] = [29.51, -2.25, 29.52, -2.24];
const PLOTS: GeoJSON.FeatureCollection = {
  type: 'FeatureCollection',
  features: [
    {
      type: 'Feature',
      properties: { number: 1 },
      geometry: {
        type: 'Polygon',
        coordinates: [
          [
            [29.511, -2.249],
            [29.512, -2.249],
            [29.512, -2.248],
            [29.511, -2.249],
          ],
        ],
      },
    },
  ],
};
const CARD = { id: 'plots', service: 4, service_name: 'Land', question: 'How many plots are there?', preview: '', status_label: 'Ready' };
const DECK = {
  photo: { summary: '', layer_id: 'L1', name: PHOTO.name, place: null, area_ha: 2.9, bounds: BOUNDS },
  for_you: [{ ...CARD, status: 'ready' }],
  services: [{ id: 4, name: 'Land', cards: [{ ...CARD, status: 'ready' }] }],
  order: ['plots'],
  later: [],
  ask_sage: [],
  seed: 0,
};
const ANSWER = {
  ...CARD,
  status: 'ready',
  what: 'Ingabe found 1 plot in this photo.',
  why: 'It matters.',
  todo: 'Walk it.',
  how_sure: { level: 'medium', label: 'Medium', bars: 2, because: [], surer: null },
  facts: [],
  items: [],
  progress: null,
  overlay: { kind: 'plots', legend: 'Plots', geojson: PLOTS },
  terms: [],
  downloads: [],
  ask_sage: [],
  upload: null,
  field_check: null,
};

/** A map that remembers what each source was last given, and where it was last moved. */
function fakeMap() {
  const data: Record<string, GeoJSON.FeatureCollection> = {};
  const layers = new Set<string>();
  const map = {
    getSource: (id: string) => (id in data ? { setData: (next: GeoJSON.FeatureCollection) => (data[id] = next) } : undefined),
    addSource: (id: string, source: { data: GeoJSON.FeatureCollection }) => {
      data[id] = source.data;
    },
    getLayer: (id: string) => layers.has(id),
    addLayer: ({ id }: { id: string }) => layers.add(id),
    setPaintProperty: vi.fn(),
    setLayoutProperty: vi.fn(),
    on: vi.fn(),
    off: vi.fn(),
    once: vi.fn(),
    fitBounds: vi.fn(),
    flyTo: vi.fn(),
  };
  return { map: map as unknown as MLMap, drawn: () => data['drone-card-overlay']?.features.length ?? 0, fitBounds: map.fitBounds };
}

function Screen({ map, onAnswerOnPhoto }: { map: MLMap; onAnswerOnPhoto?: (drawn: boolean) => void }) {
  const drawer = useMapDrawer();
  return (
    <MemoryRouter>
      <MapDrawerProvider drawer={drawer}>
        <MapDrawer drawer={drawer} />
        <ToolSlot tool="questions">
          <DroneCards
            map={map}
            layers={[PHOTO]}
            hiddenLayerIDs={[]}
            historyOpen={false}
            onAskSage={vi.fn()}
            onAnswerOnPhoto={onAnswerOnPhoto}
          />
        </ToolSlot>
      </MapDrawerProvider>
    </MemoryRouter>
  );
}

beforeEach(() => {
  fetchMock.mockImplementation(async (input) => {
    const url = String(input);
    const body = url.includes('/cards/plots') ? ANSWER : url.includes('/cards') ? DECK : {};
    return new Response(JSON.stringify(body), { status: 200 });
  });
});

afterEach(() => {
  unmountAll();
  localStorage.clear();
  vi.clearAllMocks();
});

describe('an answer in the drawer', () => {
  // Roger's browser, 21 Dec 2026: "hidden" was saved before the drawer existed. The drawer showed every answer and had no
  // button to un-hide the panel, while the map still took it as hidden: no answer was ever drawn on the photo.
  it.each(['1', '0', null])('is drawn on the photo, whatever the old panel was left as (%s)', async (saved) => {
    if (saved !== null) localStorage.setItem('ingabe.droneCards.collapsed', saved);
    const { map, drawn, fitBounds } = fakeMap();
    const onPhoto = vi.fn();
    mount(<Screen map={map} onAnswerOnPhoto={onPhoto} />);
    await vi.waitFor(() => expect(byButton(/How many plots are there\?/)).not.toBeNull());
    expect(drawn()).toBe(0);
    click(byButton(/How many plots are there\?/) as HTMLButtonElement);
    await vi.waitFor(() => expect(document.body.textContent).toContain('Ingabe found 1 plot'));
    await vi.waitFor(() => expect(drawn()).toBe(1));
    expect(fitBounds).toHaveBeenCalledWith(BOUNDS, expect.anything());
    expect(onPhoto).toHaveBeenLastCalledWith(true);
  });
});

describe('the list of answers', () => {
  // Roger, 22 Dec 2026, of "Written for" and "Plots from" at its end: do people need them?
  it('holds questions and nothing to set', async () => {
    mount(<Screen map={fakeMap().map} />);
    const panel = () => document.querySelector('[data-tool=questions]');
    await vi.waitFor(() => expect(byButton(/How many plots are there\?/)).not.toBeNull());
    expect(panel()?.querySelectorAll('select, input')).toHaveLength(0);
    expect(panel()?.textContent).not.toMatch(/written for|plots from/i);
    // whose words they are in is the server's to know, from the account
    expect(fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => /audience/.test(url))).toEqual([]);
  });

  it("is as the reader left it after an answer: what the photo can't tell stays unfolded", async () => {
    const weeds = { ...CARD, id: 'weeds', question: 'Where are the weeds?', status: 'cant_tell' };
    const deck = {
      ...DECK,
      services: [{ ...DECK.services[0], cards: [...DECK.services[0].cards, weeds] }],
      order: ['plots', 'weeds'],
      later: [{ why: 'The sun was low.', cards: ['weeds'] }],
    };
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      const body = url.includes('/cards/weeds') ? { ...ANSWER, ...weeds, overlay: null } : url.includes('/cards') ? deck : {};
      return new Response(JSON.stringify(body), { status: 200 });
    });
    mount(<Screen map={fakeMap().map} />);
    const fold = () => document.querySelector<HTMLDetailsElement>('[data-tool=questions] details');
    await vi.waitFor(() => expect(fold()?.open).toBe(false));
    click(fold()?.querySelector('summary') as HTMLElement);
    await new Promise((heard) => setTimeout(heard, 20)); // the page tells of a fold a moment after it opens
    click(await findButton('Where are the weeds?'));
    click(await findButton('All answers'));
    await vi.waitFor(() => expect(fold()?.open).toBe(true));
  });
});
