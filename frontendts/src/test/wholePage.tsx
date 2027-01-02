import { apiFetch } from '@mundi/ee';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { vi } from 'vitest';
import ProjectView from '@/components/ProjectView';
import { landCalled, landLayer } from '@/lib/landMaps';
import { HOW_WE_ASK } from '@/lib/serverAway';
import type { MapLayer } from '@/lib/types';
import { click, findBy, mount, unmountAll } from '@/test/dom';
import { figureOf, keyOf, madeOf, photo, rowsOf, second } from '@/test/madeUpFarm';
import { line, onScreen } from '@/test/outside';
import { parcel } from '@/test/parcels';

// The real page of a project, from ProjectView down, over a made-up server, map program and chat line (outside.ts): a test presses what a
// person presses, and reads what stands on the screen. Nothing of the app is wired here by hand, as it was until 2027-01-02, when four
// faults between parts that were each tested lay open.

type Answer = (method: string, url: string, body: Record<string, unknown>) => Promise<Response | null> | Response | null;
export const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

export const server = {
  layers: [] as MapLayer[],
  /** What a test says itself comes before what the server says here. */
  answers: [] as Answer[],
  asked: [] as { method: string; url: string; body: Record<string, unknown> }[],
};
let changes = 0; // how often something was asked, answered or drawn on the page
const watch = new MutationObserver(() => (changes += 1));

const SQUARE: GeoJSON.Polygon = {
  type: 'Polygon',
  coordinates: [
    [
      [30.1, -2.1],
      [30.101, -2.1],
      [30.101, -2.099],
      [30.1, -2.1],
    ],
  ],
};
const styleNow = () => ({
  version: 8,
  sources: Object.fromEntries(server.layers.map(({ id }) => [id, { type: 'geojson' }])),
  layers: server.layers.map((layer) => ({
    id: `${layer.id}-drawn`,
    type: layer.type === 'raster' ? 'raster' : 'fill',
    source: layer.id,
    metadata: { 'mundi:legend': keyOf(layer) },
  })),
  metadata: { current_basemap: 'satellite' },
});
const ofLayer = (id: string) => landLayer(server.layers.find((layer) => layer.id === id) ?? photo)?.photo ?? id;

/** Field 7 of the first farm, drawn by a person, with its own figures on that farm's maps. */
export const FIELD = { satellite_plants: '0.31', satellite_leaf_water: '0.11' };
const KEPT = {
  ...{ id: 'f7', number: 7, centre: [29.5215, -2.0275], geometry: SQUARE, area_ha: 0.1, corrections: 0, kept_at: '2026-12-01T00:00:00Z' },
  facts: {
    ...{ area_said: '1,000 m²', plants_said: null, checked_said: null },
    ...{ on_map: FIELD, drawn: { satellite_plants: 0.3, satellite_leaf_water: 0.2 }, outline: 'o7' },
  },
};

const usual: Answer = (method, url, body) => {
  const [path] = url.split('?');
  const end = path.split('/').at(-1) ?? '';
  if (/^\/api\/projects\/\w+$/.test(path)) return json({ id: end, title: 'Hills', maps: ['M1'], can_edit: true, industry: 'agriculture' });
  if (path === '/api/maps/M1') return json({ map_id: 'M1', project_id: 'P1', layers: server.layers, changelog: [] });
  if (end === 'style.json') return json(styleNow());
  if (end === 'conversations') return json([]);
  if (end === 'tree') return json({ tree: [] });
  if (end === 'available') return json({ styles: ['satellite'], display_names: { satellite: 'Satellite' } });
  if (end === 'days') return json({ newest: '1 Jan 2027', quick: [], days: [], note: '' });
  if (path === '/api/rwanda/parcels') return json({ squares_a_degree: 100 });
  const { parcel: one, ...known } = parcel(url.split('/').at(-1) ?? '');
  if (end === 'by-number') return json({ type: 'FeatureCollection', features: [{ ...one, geometry: SQUARE }], ...known });
  if (path.startsWith('/api/rwanda/parcels/')) return json({ type: 'FeatureCollection', features: [], ...known });
  if (path.endsWith('/parcels/fields')) return json({ parcels: [] });
  if (end === 'field-taps')
    return json({
      ...{ prepared: true, windows: 4, max_corrections: 2, measured: '', cover_measured: '', turned_down: 0, crop_options: [] },
      kept: path.includes('/photo/') ? [KEPT] : [],
    });
  if (end === 'field-parcels') return json({ parcels: [], said: null, note: null });
  if (end === 'flown-on') return json({ flown_on: null, kept: false });
  if (method === 'DELETE') {
    server.layers = server.layers.filter((layer) => layer.id !== end);
    return json({ dag_child_map_id: 'M1' });
  }
  if (end === 'land-maps') {
    const of = String(body.place ?? url.match(/place=(.+)$/)?.[1] ?? ofLayer(String(body.layer_id ?? path.split('/').at(-2))));
    if (method !== 'POST') return json({ maps: rowsOf(of) });
    const made = madeOf(of, String(body.key));
    if (!made) return json({ detail: 'There is none.' }, 422);
    server.layers = [...server.layers.filter((layer) => layer.id !== made.id), made];
    return json({ layer_id: made.id, kind: landLayer(made)?.kind });
  }
  return json({ detail: 'Not Found' }, 404);
};

/** Before each test: the map has these layers, and a screen this wide. */
export function begin(layers: MapLayer[], width = 1280) {
  Object.assign(server, { layers, answers: [], asked: [] });
  window.innerWidth = width;
  window.innerHeight = width < 768 ? 812 : 900;
  vi.stubGlobal(
    'ResizeObserver',
    class {
      observe = () => undefined;
      unobserve = () => undefined;
      disconnect = () => undefined;
    },
  );
  vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }));
  vi.mocked(apiFetch).mockImplementation(async (input, init) => {
    const [url, method] = [decodeURIComponent(String(input)), init?.method ?? 'GET'];
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    server.asked.push({ method, url, body });
    changes += 1;
    try {
      for (const answer of [...server.answers].reverse()) {
        const said = await answer(method, url, body);
        if (said) return said;
      }
      return (await usual(method, url, body)) as Response;
    } finally {
      changes += 1;
    }
  });
}

/** The page is opened, or loaded again: what this browser kept stays. */
export async function openPage(project = 'P1') {
  watch.observe(document.body, { childList: true, subtree: true, attributes: true, characterData: true });
  mount(
    <QueryClientProvider client={new QueryClient({ defaultOptions: HOW_WE_ASK })}>
      <MemoryRouter initialEntries={[`/project/${project}`]}>
        <Routes>
          <Route path="/project/:projectId" element={<ProjectView />} />
          <Route path="/project/:projectId/:versionIdParam" element={<ProjectView />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await findBy(() => document.querySelector('[data-tool="sage"]'), 'the page');
  await settled();
}
export function closePage() {
  watch.disconnect();
  unmountAll();
  vi.unstubAllGlobals();
  [window.innerWidth, window.innerHeight] = [1024, 768];
}

/** What was asked is answered, all but what a test holds back, and page and map have come to rest: a tap goes through the page in a few
 * steps, one drawing after the other. Counted in turns of the clock, not in time, which passes also while the page is drawn. */
export async function settled(turns = 10) {
  for (let quiet = 0; quiet < turns; quiet += 1) {
    const before = changes + onScreen.changes;
    await new Promise((done) => setTimeout(done, 4));
    if (changes + onScreen.changes !== before) quiet = 0;
  }
}

const said = (text: string | null | undefined) => (text ?? '').replace(/\s+/g, ' ').trim();
const nameOf = (one: Element) => said(one.getAttribute('aria-label') ?? one.textContent);
/** What is in one of the page's tools ("sage", "layers", "fields"), open or put away. */
export const tool = (id: string) => document.querySelector<HTMLElement>(`[data-tool="${id}"]`) ?? document.body;
export const button = (name: RegExp, within: ParentNode | null = document) =>
  [...(within?.querySelectorAll<HTMLButtonElement>('button') ?? [])].find((one) => name.test(nameOf(one)));

/** Presses it, as a finger does or, with `keys`, as Enter does, and waits for what comes of it. */
export async function press(name: RegExp, within: ParentNode | null = document, keys = false) {
  const one = button(name, within);
  if (!one) throw new Error(`no ${name} among ${[...(within?.querySelectorAll('button') ?? [])].map(nameOf).join(' | ')}`);
  if (keys) {
    one.focus();
    click(one); // a click no pointer made says 0 of its presses, as this one does
  } else one.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, detail: 1 }));
  await settled();
}

const RAIL = { sage: 'Ask Sage', layers: 'Layers', fields: 'Fields' };
/** Opens one of them, where it is not open. */
export async function openTool(id: keyof typeof RAIL) {
  const tab = document.querySelector(`nav [data-tab="${id}"]`);
  if (tab?.getAttribute('aria-pressed') !== 'true') await press(new RegExp(`^${RAIL[id]}$`), document.querySelector('nav'));
}

/** The key on the map: the whole one, or the one line it is folded to. */
export const key = () =>
  document.querySelector<HTMLElement>('[aria-label="Legend"]') ??
  document.querySelector<HTMLElement>('[aria-label^="Legend:"]')?.parentElement ??
  null;
/** The list of a land's maps under Layers, and the same land's buttons over the question box. */
export const list = () => tool('layers').querySelector<HTMLElement>('section[aria-label$=", from the satellite"]');
export const strip = () => tool('sage').querySelector<HTMLElement>('section[aria-label$=", from the satellite"]');

/** Chooses other land in the key or in the list. */
export async function choose(name: RegExp, within: HTMLElement | null) {
  const chooser = button(/Choose other land$/, within);
  if (!chooser) throw new Error('nothing to choose other land with');
  chooser.focus();
  chooser.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  const item = await findBy(
    () => [...document.querySelectorAll<HTMLElement>('[role="menuitem"]')].find((one) => name.test(said(one.textContent))) ?? null,
    `${name} in the menu`,
  );
  click(item);
  await settled();
}
let actions = 0;
/** Sage does something on the map: what the chat's line then brings. */
export async function sage(updates: object) {
  actions += 1;
  const action = { map_id: 'M1', conversation_id: null, ephemeral: true, action_id: `a${actions}`, action: 'Showing', layer_id: null };
  for (const status of ['active', 'completed'])
    line.brings({ ...action, timestamp: '', completed_at: null, status, updates: { ...updates, style_json: status === 'completed' } });
  await settled();
}
/** Sage opens this registered parcel, as a tap on it does. */
export const openParcel = (number: string) => sage({ show_parcel: `9/01/01/01/${number}` });
/** The map's list of layers is another one: somebody put something on it, or took it off. */
export async function layersAre(layers: MapLayer[]) {
  server.layers = layers;
  await sage({});
}

/** The maps of the land whose colours lie on the map now. */
export const drawn = () =>
  onScreen.style.layers
    .filter((one) => one.layout?.visibility !== 'none')
    .flatMap(({ source }) => server.layers.find((layer) => layer.id === source && landLayer(layer)) ?? []);

/** What stands on the screen of the land that is spoken of: in the key, in the list, over the question box and in the box itself. */
export function says() {
  const figure = (one: Element | null | undefined) => said(one?.textContent).match(/0\.\d\d/)?.[0] ?? null;
  const called = (one: HTMLElement | null) => one?.getAttribute('aria-label')?.replace(', from the satellite', '') ?? null;
  const pressed = (one: HTMLElement | null) => figure(one?.querySelector('[aria-pressed="true"]'));
  const box = document.querySelector<HTMLInputElement>('input[aria-label="Ask Sage"]')?.placeholder ?? '';
  const blocks = [...(key()?.querySelectorAll<HTMLElement>('section[aria-label$="2027"]') ?? [])];
  const name = (one: HTMLElement) =>
    LANDS.find((land) =>
      said(one.textContent)
        .replace(/^Legend/, '')
        .startsWith(land),
    ) ?? said(one.textContent);
  return {
    /** Each map the key explains: whose, and its figure. The one that is spoken of comes first. */
    key: (blocks.length > 0 ? blocks : [key()]).flatMap((one) => (one ? [`${name(one)} ${figure(one)}`] : [])),
    list: list() && `${called(list())} ${pressed(list())}`,
    strip: strip() && `${called(strip())} ${pressed(strip())}`,
    /** What a question typed now is about; null: the farm, or the whole map. */
    question: box.match(/^Ask about (?!this)(.+)…$/)?.[1] ?? null,
    /** The card that is open. */
    card: LANDS.find((land) => document.querySelector(`section[aria-label="${land}"], [aria-label="Ask Sage about ${land}"]`)) ?? null,
    drawn: drawn().map((layer) => `${landCalled(landLayer(layer)?.photo ?? '', server.layers)} ${figureOf(layer.id)}`),
  };
}
const LANDS = ['Whole farm', photo.name, second.name, 'Field 7', 'Parcel 5854', 'Parcel 77', 'Parcel 99', 'Kivumu cell'];
