import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { MemoryRouter } from 'react-router-dom';
import { type ExternalToast, toast } from 'sonner';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DroneCards } from '@/components/DroneCards';
import { onLand } from '@/components/FoundLand';
import { MapDrawer, MapDrawerProvider, ToolSlot, useMapDrawer } from '@/components/MapDrawer';
import type { DroneCardAnswer } from '@/hooks/useDroneCards';
import { MayEdit } from '@/lib/mayEdit';
import type { MapLayer } from '@/lib/types';
import { byButton, byText, click, findButton, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { error: vi.fn() }) }));
const fetchMock = vi.mocked(apiFetch);

const PHOTO: MapLayer = { id: 'L1', name: 'Murambi', type: 'raster' };
type Ring = [number, number][];
/** One degree is 1000 px on this map; a plot is a square of 100 px. */
const box = (lon: number): Ring => [
  [lon, -2],
  [lon + 0.1, -2],
  [lon + 0.1, -1.9],
  [lon, -1.9],
];

const closed = (ring: Ring): Ring => [...ring, ring[0]];

interface Plot {
  ring: Ring;
  /** Its other piece, when a field was drawn across it. */
  rest?: Ring;
  name?: string;
  crops?: string[];
  field?: number;
  moved?: boolean;
  /** It is a registered parcel, by its whole number. */
  upi?: string;
}

/** The server's side of it (src/services/plot_corrections.py, drone_cards._field_outlines): the plots as people left them,
 * a field of the reader's own among them, and what was sent. */
function fakeServer({ inPieces = false, more = 0, byParcel = false } = {}) {
  const answers: { no: string | null; parcel?: string; second?: string } = { no: null }; // set: every change is refused with these words
  const plots = new Map<number, Plot>([
    [1, { ring: box(30) }],
    [2, { ring: box(30.2), rest: inPieces ? box(30.6) : undefined }],
    [10_001, { ring: box(30.4), field: 1 }],
  ]);
  if (byParcel) {
    plots.clear();
    plots.set(1554, { ring: box(30), upi: '9/01/01/01/1554' });
  }
  for (let number = 3; number < 3 + more; number++) plots.set(number, { ring: box(31 + number) });
  const off = new Map<number, Plot>();
  const sent: [string, unknown][] = [];
  const CROPS = [
    { id: 'maize', label: 'Maize' },
    { id: 'beans', label: 'Beans' },
  ];
  const label = (number: number, plot: Plot) => (plot.field ? `Field ${plot.field}` : `${plot.upi ? 'Parcel' : 'Plot'} ${number}`);
  const name = (number: number, plot: Plot) => (plot.name ? `${plot.name} · ${label(number, plot).toLowerCase()}` : label(number, plot));
  const outlines = () => ({
    id: 'field_outlines',
    service: 4,
    service_name: 'Land',
    question: 'Where are my fields?',
    preview: '',
    status: 'ready',
    status_label: 'Ready',
    what: `${plots.size} plots: 0.60 ha of the 2.9 ha in this photo.`,
    why: '',
    todo: '',
    how_sure: { level: 'medium', label: 'Medium', bars: 2, because: [], surer: null },
    facts: [],
    items: [],
    progress: null,
    overlay: {
      kind: 'plots',
      legend: 'Plots',
      geojson: {
        type: 'FeatureCollection',
        features: [...plots].map(([number, plot]) => ({
          type: 'Feature',
          geometry: plot.rest
            ? { type: 'MultiPolygon', coordinates: [[closed(plot.ring)], [closed(plot.rest)]] }
            : { type: 'Polygon', coordinates: [closed(plot.ring)] },
          properties: { number, area_ha: 0.2, lon: plot.ring[0][0] + 0.05, lat: -1.95, label: `${name(number, plot)} · 0.20 ha` },
        })),
      },
    },
    plot_list: {
      columns: ['', 'Size'],
      apart: [],
      rows: [...plots].map(([number, plot]) => ({
        number,
        name: name(number, plot),
        called: label(number, plot),
        upi: plot.upi ?? null,
        share: 1,
        rate: null,
        value: '0.20 ha',
        more: '',
        facts: {
          name: name(number, plot),
          area_said: '0.20 ha',
          plants_said: number === 1 ? 'about 900 plants' : null,
          checked_said: null,
          crops: plot.crops ?? [],
          crops_said: plot.crops?.join(' and ') ?? null,
        },
        own_name: plot.name ?? null,
        field_id: plot.field ? 'f1' : null,
        line_moved: Boolean(plot.moved),
        size_note: plot.moved ? 'Line drawn by hand' : plot.upi ? 'About 60% of it is on the photo' : null,
      })),
    },
    put_right: {
      href: '/api/layer/L1/plots/{number}',
      lines: !byParcel,
      crops: CROPS,
      most_crops: 3,
      counted_by_itself: true,
      counting: false,
      taken_off: [...off.keys()].map((number) => ({ number, name: `Plot ${number}` })),
    },
    terms: [],
    downloads: [],
    ask_sage: [],
    upload: null,
    field_check: null,
  });
  const deck = {
    photo: { summary: '', layer_id: 'L1', name: PHOTO.name, place: null, area_ha: 2.9, bounds: [30, -2, 31, -1] },
    for_you: [],
    services: [],
    order: [],
    later: [],
    ask_sage: [],
    seed: 0,
  };
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
  fetchMock.mockImplementation(async (input, init) => {
    const url = String(input);
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    if (url.includes('/cards/field_outlines')) return json(outlines());
    if (url.includes('/cards')) return json(deck);
    if (url.endsWith('/field-parcels')) {
      if (!answers.parcel) return json({ detail: 'Not Found' }, 404); // switched off
      const parcels = [answers.parcel, ...(answers.second ? [answers.second] : [])].map((upi) => ({
        ...{ upi, number: upi.split('/').at(-1), size: '2,730 m²', part: 'about half of the field', at: [29.95, -1.95] },
        geometry: { type: 'Polygon', coordinates: [closed(box(29.9))] },
      }));
      if (answers.second) return json({ parcels, said: 'On 2 parcels', note: 'Close to the line with 8' });
      return json({ parcels, said: answers.parcel, note: '2,730 m² in the land register' });
    }
    if (url.endsWith('/field-taps/moved-line'))
      return json({ area_ha: 0.31, geometry: { type: 'Polygon', coordinates: [closed(body.moved)] }, tidied: false });
    const number = Number(url.match(/\/plots\/(\d+)/)?.[1]);
    const plot = plots.get(number) ?? off.get(number);
    if (init?.method && plot) {
      sent.push([`${init.method} ${url}`, body]);
      if (answers.no) return json({ detail: answers.no }, 422);
      if (url.endsWith('/check')) plot.crops = [body.crop, ...body.also].filter(Boolean);
      else {
        if (body.name && [...plots].some(([n, p]) => n !== number && p.name === body.name))
          return json({ detail: 'Plot 1 already has this name.' }, 422);
        if ('name' in body) plot.name = body.name || undefined;
        if ('line' in body) Object.assign(plot, { ring: body.line ?? box(30.2), moved: Boolean(body.line) });
        if (body.off === true) {
          plots.delete(number);
          off.set(number, plot);
        } else if (body.off === false) {
          off.delete(number);
          plots.set(number, plot);
        }
      }
      return json({ number });
    }
    return json({});
  });
  return { sent, answers };
}

/** The map as these screens use it: what each source was last given, and a reader's taps and drags on it. */
function fakeMap() {
  const sources: Record<string, GeoJSON.FeatureCollection> = {};
  const layers = new Set<string>();
  const handlers = new Map<string, ((e: unknown) => void)[]>();
  const heard = (name: string, layer: unknown, fn?: unknown) => ({
    key: typeof layer === 'string' ? `${name}:${layer}` : name,
    fn: (fn ?? layer) as (e: unknown) => void,
  });
  const at = (c: [number, number]) => ({ x: c[0] * 1000, y: -c[1] * 1000 });
  const pieces = ({ geometry }: GeoJSON.Feature) =>
    geometry.type === 'MultiPolygon' ? geometry.coordinates.map(([ring]) => ring) : [(geometry as GeoJSON.Polygon).coordinates[0]];
  const under = ({ x, y }: { x: number; y: number }) =>
    (sources['drone-card-overlay']?.features ?? []).filter((f) =>
      pieces(f).some((piece) => {
        const ring = piece.map((c) => at(c as [number, number]));
        const [xs, ys] = [ring.map((p) => p.x), ring.map((p) => p.y)];
        return x >= Math.min(...xs) && x <= Math.max(...xs) && y >= Math.min(...ys) && y <= Math.max(...ys);
      }),
    );
  const map = {
    getSource: (id: string) => (id in sources ? { setData: (next: GeoJSON.FeatureCollection) => (sources[id] = next) } : undefined),
    addSource: (id: string, source: { data: GeoJSON.FeatureCollection }) => (sources[id] = source.data),
    getLayer: (id: string) => layers.has(id),
    addLayer: ({ id }: { id: string }) => layers.add(id),
    moveLayer: vi.fn(),
    setFilter: vi.fn(),
    setPaintProperty: vi.fn(),
    setLayoutProperty: vi.fn(),
    style: {},
    isStyleLoaded: () => true,
    getCanvas: () => ({ style: {} }),
    project: (c: [number, number]) => at(c),
    unproject: ([x, y]: [number, number]) => ({ lng: x / 1000, lat: -y / 1000 }),
    queryRenderedFeatures: (point: { x: number; y: number }) => under(point),
    cameraForBounds: vi.fn((_: [[number, number], [number, number]]) => ({ center: [30, -2], zoom: 18 })),
    easeTo: vi.fn(),
    getBearing: () => 0,
    flyTo: vi.fn(),
    fitBounds: vi.fn(),
    once: vi.fn(),
    on: (name: string, layer: unknown, fn?: unknown) => {
      const h = heard(name, layer, fn);
      handlers.set(h.key, [...(handlers.get(h.key) ?? []), h.fn]);
    },
    off: (name: string, layer: unknown, fn?: unknown) => {
      const h = heard(name, layer, fn);
      handlers.set(
        h.key,
        (handlers.get(h.key) ?? []).filter((one) => one !== h.fn),
      );
    },
  };
  const fire = (name: string, c: [number, number]) => {
    const e = { point: at(c), lngLat: { lng: c[0], lat: c[1] }, preventDefault: vi.fn() };
    for (const fn of handlers.get(name) ?? []) fn(e);
  };
  return {
    map: map as unknown as MLMap,
    tap: (c: [number, number]) => fire('click', c),
    drag: (from: [number, number], to: [number, number]) => {
      fire('mousedown', from);
      fire('mousemove', to);
      fire('mouseup', to);
    },
    /** The box the map was last asked to show whole: west, south, east, north. */
    shown: () =>
      map.cameraForBounds.mock.calls
        .at(-1)?.[0]
        .flat()
        .map((edge) => Number(edge.toFixed(6))),
    /** The west edge of each piece of a plot on the land. */
    west: (number: number) =>
      (sources['drone-card-overlay']?.features ?? [])
        .filter((f) => f.properties?.number === number)
        .flatMap(pieces)
        .map((ring) => Math.min(...ring.map((c) => c[0]))),
    /** The plots on the land, by number, and the line being moved. */
    plots: () => (sources['drone-card-overlay']?.features ?? []).map((f) => f.properties?.number),
    line: () => (sources['move-line']?.features.find((f) => f.geometry.type === 'Polygon')?.geometry as GeoJSON.Polygon)?.coordinates[0],
    /** The registered parcels drawn around the open plot. */
    parcels: () => (sources['plot-parcels']?.features ?? []).map((f) => f.properties?.upi ?? f.properties?.label),
    /** Which plot is drawn as picked. */
    picked: () => map.setFilter.mock.calls.filter(([id]) => id === 'drone-card-picked').at(-1)?.[1]?.[2],
  };
}

function Screen({ map, ...told }: { map: MLMap } & Partial<React.ComponentProps<typeof DroneCards>>) {
  const drawer = useMapDrawer();
  return (
    <MemoryRouter>
      <MapDrawerProvider drawer={drawer}>
        <MapDrawer drawer={drawer} />
        <ToolSlot tool="questions">
          <DroneCards map={map} layers={[PHOTO]} hiddenLayerIDs={[]} historyOpen={false} onAskSage={vi.fn()} {...told} />
        </ToolSlot>
      </MapDrawerProvider>
    </MemoryRouter>
  );
}

const title = () => document.querySelector('dl')?.parentElement?.querySelector('h3')?.textContent ?? null;
const type = (label: string, text: string) => {
  const input = document.querySelector(`input[aria-label="${label}"]`) as HTMLInputElement;
  (Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set as (v: string) => void).call(input, text);
  input.dispatchEvent(new Event('input', { bubbles: true }));
};

beforeEach(() => localStorage.setItem('ingabe.oneDrawer.tool', 'fields'));
afterEach(() => {
  unmountAll();
  localStorage.clear();
  fetchMock.mockReset();
  vi.clearAllMocks();
});

describe('the plots Ingabe found, in Fields', () => {
  it('open the same card from the list and from the land, one at a time, with no box on the map', async () => {
    fakeServer();
    const m = fakeMap();
    const told: (string | undefined)[] = [];
    mount(<Screen map={m.map} onPlotPicked={(plot) => told.push(plot?.name)} />);
    // the reader's own field is among the plots, but its own panel (FieldTaps) lists and draws it, above these
    await vi.waitFor(() => expect(m.plots()).toEqual([1, 2]));
    expect(byButton(/^Plot 1/)).not.toBeNull();
    expect(byButton(/^Field 1/)).toBeNull();

    click(byButton(/^Plot 1/) as HTMLButtonElement);
    await vi.waitFor(() => expect(title()).toBe('Plot 1'));
    expect(byText('about 900')).not.toBeNull();
    expect(byButton(/^Plot 2/)).toBeNull(); // the list waits behind the card
    expect(m.picked()).toBe(1);

    m.tap([30.25, -1.95]);
    await vi.waitFor(() => expect(title()).toBe('Plot 2'));
    expect(told.at(-1)).toBe('Plot 2'); // the map's question box asks about it
    expect(document.querySelector('.maplibregl-popup')).toBeNull();
    m.tap([30.9, -1.95]); // beside every plot: none is picked
    await vi.waitFor(() => expect(byButton(/^Plot 2/)).not.toBeNull());
    expect(told.at(-1)).toBeUndefined();
  });

  it("say which registered parcel the open one lies on, and draw that parcel's line until it closes", async () => {
    const server = fakeServer();
    server.answers.parcel = '9/01/01/01/1';
    const m = fakeMap();
    mount(<Screen map={m.map} />);
    click(await findButton(/^Plot 1/));
    await vi.waitFor(() => expect(byText('9/01/01/01/1')).not.toBeNull());
    expect(byText('2,730 m² in the land register')).not.toBeNull();
    expect(m.parcels()).toEqual(['9/01/01/01/1', '1']); // its line, and its number on it
    click(byButton('All fields') as HTMLButtonElement);
    await vi.waitFor(() => expect(m.parcels()).toEqual([]));
  });

  it('list each parcel of a plot that lies on more than one, with how much of the plot is on it', async () => {
    const server = fakeServer();
    server.answers.parcel = '9/01/01/01/1';
    server.answers.second = '9/01/01/01/2';
    const m = fakeMap();
    mount(<Screen map={m.map} />);
    click(await findButton(/^Plot 1/));
    await vi.waitFor(() => expect(byText('On 2 parcels')).not.toBeNull());
    expect([...document.querySelectorAll('dd li')].map((li) => li.textContent)).toEqual([
      '9/01/01/01/1about half of the field, parcel of 2,730 m²',
      '9/01/01/01/2about half of the field, parcel of 2,730 m²',
    ]);
    expect(byText('Close to the line with 8')).not.toBeNull();
  });

  it('show a person who may only look what is known, and no button the server would refuse', async () => {
    localStorage.setItem('ingabe.oneDrawer.tool', 'sage'); // from when they could edit: what the photo tells shows instead
    fakeServer();
    const m = fakeMap();
    mount(
      <MayEdit.Provider value={false}>
        <Screen map={m.map} />
      </MayEdit.Provider>,
    );
    const tabs = () =>
      [...document.querySelectorAll('[data-tab]')].map(
        (b) => `${b.textContent}${b.getAttribute('aria-pressed') === 'true' ? ' (open)' : ''}`,
      );
    await vi.waitFor(() => expect(tabs()).toEqual(['Answers (open)', 'Fields', 'Layers'])); // no Ask Sage
    click(byButton('Fields') as HTMLButtonElement);
    click(await findButton(/^Plot 1/));
    await vi.waitFor(() => expect(title()).toBe('Plot 1'));
    expect(byText('about 900')).not.toBeNull();
    const card = document.querySelector('section[aria-label="Plot 1"]') as HTMLElement;
    expect([...card.querySelectorAll('button')].map((b) => b.textContent?.trim())).toEqual(['All fields']);
    expect(tabs()).toEqual(['Answers', 'Fields (open)', 'Layers']);
  });

  it('take the name and the crop a person gives, and say why one is refused', async () => {
    const server = fakeServer();
    const m = fakeMap();
    mount(<Screen map={m.map} />);
    click(await findButton(/^Plot 1/));
    click(await findButton('Name it'));
    await vi.waitFor(() => expect(document.querySelector('input[aria-label="Your own name for Plot 1"]')).not.toBeNull());
    type('Your own name for Plot 1', 'Nursery');
    click(await findButton('Save'));
    await vi.waitFor(() => expect(title()).toBe('Nursery · plot 1'));
    click(await findButton('What grows here?'));
    click(await findButton('Beans'));
    click(await findButton('Save'));
    await vi.waitFor(() => expect(byText('Beans, 0.20 ha')).not.toBeNull());
    expect(server.sent).toEqual([
      ['PATCH /api/layer/L1/plots/1', { name: 'Nursery' }],
      ['POST /api/layer/L1/plots/1/check', { crop: 'beans', also: [] }],
    ]);

    click(await findButton(/All fields/));
    click(await findButton(/^Plot 2/));
    click(await findButton('Name it'));
    await vi.waitFor(() => expect(document.querySelector('input[aria-label="Your own name for Plot 2"]')).not.toBeNull());
    type('Your own name for Plot 2', 'Nursery');
    click(await findButton('Save'));
    await vi.waitFor(() => expect(byText('Plot 1 already has this name.')).not.toBeNull());
    expect(title()).toBe('Plot 2');
  });

  it('are taken off at one tap when they are no field, and put back from the message or, later, from the list', async () => {
    const server = fakeServer();
    const m = fakeMap();
    mount(<Screen map={m.map} />);
    const off = async () => {
      click(await findButton(/^Plot 2/));
      click(await findButton('Not a field'));
      await vi.waitFor(() => expect(m.plots()).toEqual([1]));
      await vi.waitFor(() => expect(byText('Taken off, in no answer:')).not.toBeNull());
    };
    await off();
    const [said, { action }] = vi.mocked(toast).mock.calls[0] as [
      string,
      ExternalToast & { action: { label: string; onClick: () => void } },
    ];
    expect([said, action.label]).toEqual(['Plot 2 is out of every answer now.', 'Put it back']);
    action.onClick();
    await vi.waitFor(() => expect(m.plots()).toEqual([1, 2]));
    expect(byText('Taken off, in no answer:')).toBeNull();
    await off();
    click(await findButton('Put it back'));
    await vi.waitFor(() => expect(m.plots()).toEqual([1, 2]));
    const [away, back] = [{ off: true }, { off: false }].map((said) => ['PATCH /api/layer/L1/plots/2', said]);
    expect(server.sent).toEqual([away, back, away, back]);
  });

  it('stay as they are when the server refuses, and the reader is told why each time', async () => {
    const { answers } = fakeServer();
    const m = fakeMap();
    mount(<Screen map={m.map} />);
    const reason = 'This map cannot be changed just now.';
    answers.no = reason;
    click(await findButton(/^Plot 2/));
    click(await findButton('Not a field'));
    await vi.waitFor(() => expect(byText(reason)).not.toBeNull());
    expect([title(), m.plots(), vi.mocked(toast).mock.calls.length]).toEqual(['Plot 2', [1, 2], 0]);

    answers.no = null;
    click(await findButton('Not a field'));
    await vi.waitFor(() => expect(m.plots()).toEqual([1]));
    answers.no = reason;
    const { action } = vi.mocked(toast).mock.lastCall?.[1] as ExternalToast & { action: { onClick: () => void } };
    action.onClick();
    await vi.waitFor(() => expect(vi.mocked(toast.error).mock.lastCall?.[0]).toBe(reason));
    expect(byText(reason)).toBeNull(); // said once, where the reader pressed
    click(await findButton('Put it back'));
    await vi.waitFor(() => expect(byText(reason)).not.toBeNull());
    expect(m.plots()).toEqual([1]);
  });

  it('are asked about by their number, as plots Ingabe found and not fields of the reader', async () => {
    fakeServer();
    const ask = vi.fn();
    mount(<Screen map={fakeMap().map} onAskSage={ask} />);
    click(await findButton(/^Plot 2/));
    await vi.waitFor(() => expect(title()).toBe('Plot 2'));
    type('Ask Sage about Plot 2', 'is it weedy?');
    click(await findButton('Ask'));
    expect(ask).toHaveBeenCalledExactlyOnceWith(
      'About Plot 2, a plot Ingabe found on the drone photo "Murambi" (not a field I outlined; 0.20 ha, centred at latitude -1.95, longitude 30.25): is it weedy?',
    );
  });

  it('are its registered parcels where the photo goes by those, whose line nobody moves here', async () => {
    fakeServer({ byParcel: true });
    const ask = vi.fn();
    mount(<Screen map={fakeMap().map} onAskSage={ask} />);
    click(await findButton(/^Parcel 1554/));
    await vi.waitFor(() => expect(title()).toBe('Parcel 1554'));
    expect(byText('About 60% of it is on the photo')).not.toBeNull();
    expect(byButton('Move its line')).toBeNull();
    for (const change of ['What grows here?', 'Name it', 'No farm land']) expect(byButton(change)).not.toBeNull();
    type('Ask Sage about Parcel 1554', 'how many plants are here?');
    click(await findButton('Ask'));
    expect(ask).toHaveBeenCalledExactlyOnceWith(
      'About Parcel 1554, a registered parcel on the drone photo "Murambi" (land register number 9/01/01/01/1554; 0.20 ha, centred at latitude -1.95, longitude 30.05): how many plants are here?',
    );
  });

  it('have one card: a parcel opened by a tap or its number opens it here, and the register shows no second one', async () => {
    fakeServer({ byParcel: true });
    const taken = vi.fn();
    mount(<Screen map={fakeMap().map} parcelOpen="9/01/01/01/1554" onParcelTaken={taken} />);
    await vi.waitFor(() => expect(title()).toBe('Parcel 1554'));
    expect(taken).toHaveBeenCalledOnce();
    unmountAll();
    mount(<Screen map={fakeMap().map} parcelOpen="9/01/01/02/1554" onParcelTaken={taken} />); // the same short number in the next cell
    await findButton(/^Parcel 1554/);
    expect(title()).toBeNull();
    expect(taken).toHaveBeenCalledOnce();
  });

  it('leave the number to the land register where that stands on the map, and say there only what they add', () => {
    const answer = (parcel?: string) =>
      ({
        overlay: { kind: 'plots', legend: '', geojson: { type: 'FeatureCollection', features: [{ properties: { number: 5, parcel } }] } },
        plot_list: { columns: ['', ''], apart: [], rows: [{ number: 5, called: 'x', facts: { on_map: { plants: '0.70' } } }] },
      }) as unknown as DroneCardAnswer;
    const said = (...asked: Parameters<typeof onLand>) => onLand(...asked)?.overlay?.geojson.features[0].properties;
    expect(said(answer('9/01/01/01/5'), null, 'plants', null, true)).toMatchObject({ numbered: true, said: '0.70' });
    expect(said(answer('9/01/01/01/5'), null, 'plants', null, false)).not.toHaveProperty('numbered');
    expect(said(answer(), null, null, null, true)).not.toHaveProperty('numbered'); // a plot has no number but its own
  });

  it("have their line moved to the true edge, and Ingabe's line given back", async () => {
    const server = fakeServer();
    const m = fakeMap();
    const moving: boolean[] = [];
    mount(<Screen map={m.map} onPlotMoving={(on) => moving.push(on)} />);
    click(await findButton(/^Plot 2/));
    click(await findButton('Move its line'));
    // its own outline gives way to the line being moved; its neighbour stays to be followed
    await vi.waitFor(() => expect(m.plots()).toEqual([1]));
    await vi.waitFor(() => expect(m.line()).toHaveLength(5));
    expect(moving.at(-1)).toBe(true);
    m.tap([30.05, -1.95]); // a tap on the neighbour is no pick while the line is moved
    expect(byButton('Keep this line')).not.toBeNull();

    m.drag([30.3, -1.95], [30.35, -1.95]);
    await vi.waitFor(() => expect(byText('0.31 ha')).not.toBeNull());
    click(await findButton('Keep this line'));
    await vi.waitFor(() => expect(title()).toBe('Plot 2'));
    expect(byText('Line drawn by hand')).not.toBeNull();
    expect(m.plots()).toEqual([1, 2]);
    expect(moving.at(-1)).toBe(false);
    const [where, what] = server.sent[0] as [string, { line: Ring }];
    expect(where).toBe('PATCH /api/layer/L1/plots/2');
    expect(Object.keys(what)).toEqual(['line']);
    expect(Math.max(...what.line.map((c) => c[0]))).toBeCloseTo(30.35, 6);

    click(await findButton("Use Ingabe's line again"));
    await vi.waitFor(() => expect(byButton("Use Ingabe's line again")).toBeNull());
    expect(server.sent[1]).toEqual(['PATCH /api/layer/L1/plots/2', { line: null }]);
  });

  it('that a field was drawn across are shown whole, and the line to move is that of the largest piece', async () => {
    const server = fakeServer({ inPieces: true });
    const m = fakeMap();
    mount(<Screen map={m.map} />);
    click(await findButton(/^Plot 2/));
    await vi.waitFor(() => expect(m.shown()).toEqual([30.2, -2, 30.7, -1.9])); // both pieces, from the first to the last
    expect(m.west(2)).toEqual([30.2, 30.6]);
    m.tap([30.65, -1.95]); // the small piece is Plot 2 as much as the large one
    await vi.waitFor(() => expect(title()).toBe('Plot 2'));

    click(await findButton('Move its line'));
    await vi.waitFor(() => expect(byText(/^Plot 2, its largest piece/)).not.toBeNull()); // its size is not the plot's: not said
    expect(byText('0.20 ha')).toBeNull();
    // the line comes onto the map just after the words: on a busy computer the test read the map in between
    await vi.waitFor(() => expect(m.line()?.map((c) => c[0])).toEqual(closed(box(30.2)).map((c) => c[0])));
    expect(m.west(2)).toEqual([30.6]); // the other stays on the land
    m.drag([30.3, -1.95], [30.35, -1.95]);
    await vi.waitFor(() => expect(byText('0.31 ha')).not.toBeNull());
    click(await findButton('Keep this line'));
    await vi.waitFor(() => expect(m.west(2)).toEqual([30.2, 30.6]));
    expect(server.sent).toHaveLength(1);
  });

  it('lead whoever works with keys into a step of the card, and back to its button', async () => {
    fakeServer();
    const m = fakeMap();
    mount(<Screen map={m.map} />);
    click(await findButton(/^Plot 1/));
    const onIt = () => (document.activeElement as HTMLElement).getAttribute('aria-label') ?? document.activeElement?.textContent;
    await vi.waitFor(() => expect(title()).toBe('Plot 1'));
    click(await findButton('Name it'));
    await vi.waitFor(() => expect(onIt()).toBe('Your own name for Plot 1'));
    click(await findButton('Cancel'));
    await vi.waitFor(() => expect(onIt()).toBe('Name it'));
    click(await findButton('What grows here?'));
    await vi.waitFor(() => expect(onIt()).toMatch(/^What grows here\? Where crops grow mixed/));
    click(await findButton('Cancel'));
    await vi.waitFor(() => expect(onIt()).toBe('What grows here?'));
  });

  it('take whoever works with keys to the card that opens, and back to its row when it closes', async () => {
    fakeServer();
    mount(<Screen map={fakeMap().map} />);
    const row = await findButton(/^Plot 2/);
    row.focus();
    click(row);
    await vi.waitFor(() => expect(title()).toBe('Plot 2'));
    await vi.waitFor(() => expect(document.activeElement?.textContent).toBe('Plot 2'));
    const back = await findButton('All fields');
    back.focus();
    const moves = vi.spyOn(HTMLElement.prototype, 'focus');
    click(back);
    await vi.waitFor(() => expect(document.activeElement).toBe(byButton(/^Plot 2/)));
    expect(moves).toHaveBeenLastCalledWith({ preventScroll: true }); // the list stays where it was read
    moves.mockRestore();
    // someone who is typing, or moves the map with the arrow keys, keeps their place
    const elsewhere = document.body.appendChild(document.createElement('input'));
    elsewhere.focus();
    click(await findButton(/^Plot 1/));
    await vi.waitFor(() => expect(title()).toBe('Plot 1'));
    click(await findButton('All fields'));
    await findButton(/^Plot 1/);
    expect(document.activeElement).toBe(elsewhere);
  });

  it("step aside for the line of the reader's field, and let its card have the drawer", async () => {
    fakeServer();
    const m = fakeMap();
    mount(<Screen map={m.map} fieldInUse />);
    await vi.waitFor(() => expect(m.plots()).toEqual([1, 2])); // still there to be tapped
    expect(byButton(/^Plot 1/)).toBeNull();
    unmountAll();
    const waiting = fakeMap();
    mount(<Screen map={waiting.map} fieldInUse fieldAtWork="tap" />);
    await vi.waitFor(() => expect(waiting.plots()).toEqual([1, 2])); // to see which field is missing
    unmountAll();
    const other = fakeMap();
    mount(<Screen map={other.map} fieldInUse fieldAtWork="line" />);
    await new Promise((r) => setTimeout(r, 30));
    expect(other.plots()).toEqual([]);
  });

  // Roger, 22 Dec 2026: "Plots from whether Ingabe or someone else don't matter and it needs to be gone"
  it('are listed as the land they are, with no word of who drew them and nothing to choose', async () => {
    fakeServer({ more: 14 });
    mount(<Screen map={fakeMap().map} />);
    await findButton(/^Plot 1/);
    const fields = document.querySelector('[data-tool=fields]') as HTMLElement;
    expect(fields.textContent).toContain('17 plots: 0.60 ha of the 2.9 ha in this photo.'); // every plot, the reader's field too
    expect(fields.querySelector('select, h3')).toBeNull();
    expect(fields.textContent).not.toMatch(/Ingabe|by hand|Plots from/);
    // a long list is cut, and the button says how much is behind it
    expect(byButton(/^Plot 13/)).toBeNull();
    click(await findButton('Show 4 more'));
    await findButton(/^Plot 16/);
    click(await findButton('Show fewer'));
    await vi.waitFor(() => expect(byButton(/^Plot 16/)).toBeNull());
  });
});
