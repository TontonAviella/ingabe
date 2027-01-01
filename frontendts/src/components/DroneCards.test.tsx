import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DroneCards } from '@/components/DroneCards';
import { MapDrawer, MapDrawerProvider, ToolSlot, useMapDrawer } from '@/components/MapDrawer';
import { MayEdit } from '@/lib/mayEdit';
import type { AnswerCard, MapLayer } from '@/lib/types';
import { byButton, click, findButton, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

// The marks pinned to the land, as the page would hold them.
vi.mock('maplibre-gl', async (original) => ({
  ...(await original<typeof import('maplibre-gl')>()),
  Marker: class {
    element: HTMLElement;
    constructor({ element }: { element: HTMLElement }) {
      this.element = element;
    }
    setLngLat([lon, lat]: [number, number]) {
      this.element.dataset.at = `${lon},${lat}`;
      return this;
    }
    addTo() {
      document.body.append(this.element);
      return this;
    }
    remove() {
      this.element.remove();
    }
  },
}));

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
    easeTo: vi.fn(),
    getBearing: () => 0,
    cameraForBounds: (shows: unknown) => ({ shows }),
  };
  return {
    map: map as unknown as MLMap,
    drawn: () => data['drone-card-overlay']?.features.length ?? 0,
    fitBounds: map.fitBounds,
    easeTo: map.easeTo,
  };
}

function Screen({
  map,
  onAnswerOnPhoto,
  asked,
  onAskedTaken,
}: {
  map: MLMap;
  onAnswerOnPhoto?: (drawn: boolean) => void;
  asked?: AnswerCard;
  onAskedTaken?: () => void;
}) {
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
            asked={asked}
            onAskedTaken={onAskedTaken}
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

  it('says under the button for a document what it takes', async () => {
    const upload = { label: 'Add a soil lab report', href: '/api/layer/L1/records', accept: '.pdf', takes: 'PDF, photo or spreadsheet' };
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      const body = url.includes('/cards/plots') ? { ...ANSWER, upload } : url.includes('/cards') ? DECK : {};
      return new Response(JSON.stringify(body), { status: 200 });
    });
    mount(<Screen map={fakeMap().map} />);
    click(await findButton(/How many plots are there\?/));
    await findText('Add a soil lab report');
    expect(document.body.textContent).toContain('PDF, photo or spreadsheet');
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
    // one wording for everybody: nothing about the reader is sent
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

  it('takes whoever works with keys to the answer that opens, and back to its question, and so when there is none', async () => {
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/cards/')) {
        return new Response(JSON.stringify({ detail: 'The photo is away.' }), {
          status: 503,
          headers: { 'content-type': 'application/json' },
        });
      }
      return new Response(JSON.stringify(url.includes('/cards') ? DECK : {}), { status: 200 });
    });
    const press = (button: HTMLElement) => {
      button.focus();
      click(button);
    };
    const question = DECK.services[0].cards[0].question;
    const row = () => document.querySelector(`[data-answer="${DECK.services[0].cards[0].id}"]`);
    mount(<Screen map={fakeMap().map} />);
    press(await findButton(new RegExp(question.slice(0, 20))));
    await vi.waitFor(() => expect(document.activeElement?.textContent).toBe('All answers'));
    press(await findButton('All answers'));
    await vi.waitFor(() => expect(document.activeElement).toBe(row()));
    unmountAll();
    fetchMock.mockImplementation(async (input) => {
      const url = String(input);
      return new Response(JSON.stringify(url.includes('/cards/') ? ANSWER : url.includes('/cards') ? DECK : {}), { status: 200 });
    });
    mount(<Screen map={fakeMap().map} />);
    press(await findButton(new RegExp(question.slice(0, 20))));
    await vi.waitFor(() => expect(document.activeElement?.textContent).toBe(question));
    press(await findButton('All answers'));
    await vi.waitFor(() => expect(document.activeElement).toBe(row()));
  });
});

describe('what someone should check on the ground', () => {
  const QUESTION = 'What should someone check on the ground?';
  const HREF = '/api/layer/L1/close-look';
  const PLACES = ['A', 'B'].map((mark, i) => ({
    mark,
    name: `Place ${mark}`,
    lon: 29.511 + i / 1000,
    lat: -2.245,
    ground: {
      type: 'Polygon',
      coordinates: [
        [
          [29.5108 + i / 1000, -2.2452],
          [29.5112 + i / 1000, -2.2452],
          [29.5112 + i / 1000, -2.2448],
          [29.5108 + i / 1000, -2.2452],
        ],
      ],
    },
    picture: `${HREF}/squares/${i + 1}.jpg`,
    said: [
      { label: 'Looks like', text: `Banana ${mark}.` },
      { label: 'Weeds', text: `Grass ${mark}.` },
    ],
  }));
  const SAID = {
    none: 'Nobody has asked for this yet. Sage can look at the whole photo.',
    working: 'Sage is looking at this photo now. It takes a few minutes.',
    failed: 'The close look did not work this time.',
    spent: 'Ingabe has taken all the close looks it can for today. Ask again tomorrow.',
    ready: '2 things to check on the ground. Sage, an AI, looked at the whole photo.',
  };
  const STATUS = { none: 'partly', failed: 'partly', spent: 'partly', working: 'working', ready: 'ready' } as const;

  /** A server whose close look stands at `state`; asking for one puts it to work. */
  function server(state: keyof typeof SAID) {
    const now = { state, asked: 0 };
    fetchMock.mockImplementation(async (input, init) => {
      const url = String(input);
      const card = { ...CARD, id: 'close_look', question: QUESTION, status: STATUS[now.state], must_ask: STATUS[now.state] === 'partly' };
      if (url === HREF && init?.method === 'POST') {
        now.asked += 1;
        now.state = 'working';
      }
      const look = {
        state: now.state,
        href: HREF,
        checks: now.state === 'ready' ? ['The track is worn.', 'A roof is gone.'] : [],
        places: now.state === 'ready' ? PLACES : [],
      };
      const body = url.includes('/cards/close_look')
        ? { ...ANSWER, ...card, what: SAID[now.state], overlay: null, look }
        : url.includes('/cards')
          ? { ...DECK, services: [{ ...DECK.services[0], cards: [...DECK.services[0].cards, card] }], order: ['plots', 'close_look'] }
          : {};
      return new Response(JSON.stringify(body), { status: 200 });
    });
    return now;
  }

  const pins = () => [...document.querySelectorAll<HTMLElement>('.close-look-bubble')];

  beforeEach(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  // It sends pictures of the land to a model outside Ingabe; until 2026-12-16 it started by itself.
  it('is looked for only when a person asks, who is told where the pictures go', async () => {
    const now = server('none');
    mount(<Screen map={fakeMap().map} />);
    click(await findButton(new RegExp(QUESTION)));
    const ask = await findButton('Take a close look');
    expect(document.body.textContent).toContain('the AI model behind Sage, outside Ingabe');
    expect(document.body.textContent).not.toContain('How sure');
    expect(now.asked).toBe(0);
    click(ask);
    await findText(/Sage is looking at this photo now\./);
    expect(now.asked).toBe(1);
    expect(byButton('Take a close look')).toBeNull();
    // the button is gone: a reader who cannot see is told what came of pressing it
    expect(document.querySelector('[role=status]')?.textContent).toContain('Sage is looking at this photo now.');
  });

  it('can be asked for again when it gave no answer', async () => {
    const now = server('failed');
    mount(<Screen map={fakeMap().map} />);
    click(await findButton(new RegExp(QUESTION)));
    await findText(/did not work this time/);
    click(await findButton('Take a close look'));
    await findText(/Sage is looking at this photo now\./);
    expect(now.asked).toBe(1);
  });

  it('offers no button on a day without any more close looks', async () => {
    server('spent');
    mount(<Screen map={fakeMap().map} />);
    click(await findButton(new RegExp(QUESTION)));
    await findText(/Ask again tomorrow/);
    expect(byButton('Take a close look')).toBeNull();
  });

  it('is no question for someone who may only look at the map, and could not ask', async () => {
    server('none');
    mount(
      <MayEdit.Provider value={false}>
        <Screen map={fakeMap().map} />
      </MayEdit.Provider>,
    );
    await findButton(/How many plots are there\?/);
    expect(byButton(new RegExp(QUESTION))).toBeNull();
  });

  it('lists the things to check, and marks the places seen up close on the land only while it is open', async () => {
    server('ready');
    const onPhoto = vi.fn();
    const { map, fitBounds, easeTo } = fakeMap();
    mount(<Screen map={map} onAnswerOnPhoto={onPhoto} />);
    const question = await findButton(new RegExp(QUESTION));
    expect(pins()).toHaveLength(0);
    click(question);
    await findText('The track is worn.');
    await findText('A roof is gone.');
    await vi.waitFor(() =>
      expect(pins().map((pin) => [pin.textContent, pin.dataset.at])).toEqual([
        ['A', '29.511,-2.245'],
        ['B', '29.512,-2.245'],
      ]),
    );
    expect(onPhoto).toHaveBeenLastCalledWith(true); // whatever else lies on the photo steps aside
    expect(fitBounds).toHaveBeenCalledWith(BOUNDS, expect.anything());
    expect(document.body.textContent).not.toContain('Grass A.');

    // a mark on the land opens its place in the list; a place of the list shows itself on the land
    click(pins()[0]);
    await findText(/Grass A\./);
    expect(byButton(/^Place A/)?.getAttribute('aria-expanded')).toBe('true');
    expect(easeTo.mock.lastCall?.[0]).toMatchObject({ center: [29.511, -2.245] });
    click(await findButton(/^Place B/));
    await findText(/Grass B\./);
    expect(document.body.textContent).not.toContain('Grass A.'); // one place at a time
    expect(easeTo.mock.lastCall?.[0]).toMatchObject({
      shows: [
        [29.5118, -2.2452],
        [29.5122, -2.2448],
      ],
    }); // all of it
    await vi.waitFor(() => expect(pins().map((pin) => pin.dataset.open)).toEqual([undefined, '']));

    click(await findButton('All answers'));
    await vi.waitFor(() => expect(pins()).toHaveLength(0));
    expect(onPhoto).toHaveBeenLastCalledWith(false);
  });
});

// Roger, 2026-12-24: a question in the chat that a card answers brings the card up, instead of a model looking for the same.
describe('a card Sage answered from in the chat', () => {
  beforeEach(() => localStorage.setItem('ingabe.oneDrawer.tool', 'sage'));
  const ASKED: AnswerCard = { layer_id: 'L1', card_id: 'plots', plot: null };

  /** The page: it holds the card until it is taken. */
  function Page({ map, asked }: { map: MLMap; asked: AnswerCard }) {
    const [card, setCard] = useState<AnswerCard | undefined>(asked);
    return <Screen map={map} asked={card} onAskedTaken={() => setCard(undefined)} />;
  }

  it('is drawn on the photo while the chat stays open, and stands open in Answers', async () => {
    const { map, drawn } = fakeMap();
    mount(<Page map={map} asked={ASKED} />);
    await vi.waitFor(() => expect(drawn()).toBe(1));
    expect(document.querySelector('[data-tool=sage]')?.className).toContain('flex ');
    click(await findButton('Answers'));
    await findText('Ingabe found 1 plot in this photo.');
  });

  it('is not opened again once the reader has closed it', async () => {
    const { map, drawn } = fakeMap();
    mount(<Page map={map} asked={ASKED} />);
    await vi.waitFor(() => expect(drawn()).toBe(1));
    click(await findButton('Answers'));
    click(await findButton(/All answers/));
    await vi.waitFor(() => expect(drawn()).toBe(0));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(drawn()).toBe(0);
  });

  it('goes to the plot that was asked about', async () => {
    const { map, drawn } = fakeMap();
    const flyTo = vi.mocked(map.flyTo);
    Object.assign(map, { getZoom: () => 17 });
    Object.assign(PLOTS.features[0].properties ?? {}, { lon: 29.5115, lat: -2.2485 });
    mount(<Page map={map} asked={{ ...ASKED, plot: 1 }} />);
    await vi.waitFor(() => expect(drawn()).toBe(1));
    await vi.waitFor(() => expect(flyTo).toHaveBeenCalledTimes(1));
    expect(flyTo.mock.calls[0][0]).toMatchObject({ center: [29.5115, -2.2485] });
  });

  it('of a photo that is not on this map changes nothing', async () => {
    const { map, drawn } = fakeMap();
    mount(<Page map={map} asked={{ ...ASKED, layer_id: 'gone' }} />);
    await findButton('Answers');
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(drawn()).toBe(0);
  });
});
