import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { useEffect, useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LandInChat, landAsked } from '@/components/LandInChat';
import { LandMaps } from '@/components/LandMaps';
import { type LayerLegend, MapLegends } from '@/components/MapLegends';
import { ParcelMaps } from '@/components/ParcelMaps';
import { useHiddenLayers } from '@/hooks/useHiddenLayers';
import { type LandDay, useLandDay } from '@/hooks/useLandDay';
import { useOneParcel } from '@/hooks/useOneParcel';
import { landCalled, landLayer, type OwnLand } from '@/lib/landMaps';
import { MayEdit } from '@/lib/mayEdit';
import type { MapData, MapLayer } from '@/lib/types';
import { byButton, byText, click, findButton, findRole, findText, mount, unmountAll, unnamedControls } from '@/test/dom';
import { parcel } from '@/test/parcels';

// Roger, 2027-01-02: "there's no messy for Users to confuse Cards on different parcels". The key on the map, its tabs, the list under
// Layers and the button on a parcel's card, together as the app has them: they always speak of the same land, and say which.

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

const PARCEL = 'parcel:9/01/01/01/5854';
const photo: MapLayer = { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] };
const land = (of: string, kind: string, figure: string): MapLayer => ({
  id: `${of === 'photo' ? 'farm' : of === PARCEL ? 'own' : 'other'}-${kind}`,
  name: `${kind} ${figure}`,
  type: 'vector',
  bounds: of === 'photo' ? photo.bounds : [29.521, -2.028, 29.522, -2.027],
  metadata: { analysis_kind: kind, source_layer_id: of },
});
const FARM = [photo, land('photo', 'satellite_plants', '0.63'), land('photo', 'satellite_leaf_water', '0.22')];
const ITS = [land(PARCEL, 'satellite_plants', '0.72'), land(PARCEL, 'satellite_leaf_water', '0.35')];
const OTHER = 'parcel:9/01/01/01/77';
const ITS_TOO = [land(OTHER, 'satellite_plants', '0.41'), land(OTHER, 'satellite_growth', '0.12')];

const NAMES: Record<string, string> = { satellite_plants: 'Plants', satellite_leaf_water: 'Leaf water', satellite_growth: 'Growth' };
const COLOURS = ['#e8dfc8', '#8ca86a', '#2c6540'];
/** A layer's own key, as the server writes it: its figure is the last word of its name here. */
const keyOf = (layer: MapLayer): LayerLegend | undefined => {
  const of = landLayer(layer);
  if (!of) return undefined;
  const figure = layer.name.split(' ')[1];
  return {
    title: `${NAMES[of.kind]}, 1 Jan 2027`,
    items: COLOURS.map((color) => ({ label: color, color })),
    name: `${NAMES[of.kind]} · index`,
    land: of.photo === 'photo' ? undefined : of.photo.replace('parcel:', 'Parcel '),
    when: '1 Jan 2027',
    scene: of.kind === 'satellite_plants' ? 'plants' : 'leaf_water',
    levels: [
      { name: 'Little', word: 'Little of it', to: 0.4 },
      { name: 'Much', word: 'Much of it', to: 1 },
    ],
    level: 1,
    word: 'Much of it',
    value: figure,
    use: 'What it measures.',
    scale: { colors: COLOURS, low: 0, high: 3, low_word: 'less', high_word: 'more', mark: { at: 2, says: '' } },
  };
};

const went: unknown[] = [];
let sent: [string, unknown][] = [];
/** What the server says of a parcel without a map, where it is not simply all there. */
let answer: ((url: string) => Response) | null = null;

function Screen({
  start,
  own = null,
  open,
  mayEdit = true,
  sage = false,
  size,
  day,
  late = false,
}: {
  start: MapLayer[];
  own?: OwnLand | null;
  open?: string;
  mayEdit?: boolean;
  /** Sage's panel is open. */
  sage?: boolean;
  size?: number;
  /** An earlier day is drawn. */
  day?: LandDay['said'];
  /** The map's list of layers has a map that was put on only once "The list comes". */
  late?: boolean;
}) {
  const [layers, setLayers] = useState(start);
  const [openNow, setOpen] = useState(open ?? null);
  const shown = useHiddenLayers(layers);
  const [heard] = useState(() => new Set<() => void>());
  const now = { layers, hidden: shown.hidden };
  const [state] = useState(() => ({ now }));
  state.now = now;
  const [map] = useState(
    () =>
      ({
        getStyle: () => ({
          layers: state.now.layers.map((one) => ({ id: one.id, source: one.id, metadata: { 'mundi:legend': keyOf(one) } })),
        }),
        getLayoutProperty: (id: string) => (state.now.hidden.includes(id) ? 'none' : 'visible'),
        isStyleLoaded: () => true,
        getSource: () => undefined,
        fitBounds: (to: unknown) => went.push(to),
        on: (_: string, then: () => void) => heard.add(then),
        once: vi.fn(),
        off: (_: string, then: () => void) => heard.delete(then),
      }) as unknown as MLMap,
  );
  // biome-ignore lint/correctness/useExhaustiveDependencies: the map says so each time its layers or what shows of them changed
  useEffect(() => {
    for (const then of heard) then();
  }, [layers, shown.hidden]);
  const dates = useLandDay(map, layers, shown.hidden, shown.land);
  const comes = () => setLayers([...layers, land(PARCEL, 'satellite_plants', '0.72')]);
  const lands = {
    map: { map_id: 'M1', project_id: 'P1', layers, changelog: [] } as MapData,
    land: shown.land,
    onAdded: () => {
      if (late) went.push('made');
      else comes();
    },
  };
  const opened = openNow ? parcel(openNow, size ? { area_m2: size } : {}) : null;
  useOneParcel(opened?.parcel.properties.upi ?? null, () => setOpen(null), shown.land, layers);
  const asked = sage ? landAsked(opened, shown.land, layers) : null;
  return (
    <MayEdit.Provider value={mayEdit}>
      <div data-testid="key">
        <MapLegends map={map} dates={dates} lands={lands} own={own} />
      </div>
      <div data-testid="list">
        <LandMaps {...lands} view={map} />
      </div>
      {opened && !sage && <ParcelMaps open={opened} {...lands} />}
      <div data-testid="sage">
        {asked && (
          <LandInChat
            key={asked.photo}
            of={asked}
            dates={day && dates ? { ...dates, day: '2026-11-29', said: day } : dates}
            onSee={() => went.push('seen')}
            onLeave={() => {
              setOpen(null);
              shown.land.leave(asked.photo);
            }}
            {...lands}
          />
        )}
      </div>
      <button
        type="button"
        onClick={() => {
          setOpen(null);
          shown.land.home();
        }}
      >
        The round button of the map
      </button>
      <button type="button" onClick={comes}>
        The list comes
      </button>
      {['5854', '77'].map((number) => (
        <button type="button" key={number} onClick={() => setOpen(number)}>
          Tap on {number}
        </button>
      ))}
    </MayEdit.Provider>
  );
}

const words = (part: 'key' | 'list' | 'sage') => document.querySelector(`[data-testid="${part}"]`)?.textContent ?? '';
/** Both name this land, and both show this figure as its own. */
const both = (name: string, figure: string) =>
  vi.waitFor(() => {
    for (const part of ['key', 'list'] as const) expect(words(part)).toMatch(new RegExp(`^(Legend)?${name}`));
    expect(words('key')).toContain(figure);
    const on = document.querySelector('[data-testid="list"] button[aria-pressed="true"]')?.textContent ?? '';
    expect(on).toContain(figure);
  });
const pick = async (from: string, to: RegExp) => {
  (await findButton(from)).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
  click(await findRole('menuitem', to));
};

beforeEach(() => {
  localStorage.clear();
  went.length = 0;
  sent = [];
  answer = null;
  fetchMock.mockImplementation(async (input, init) => {
    const url = String(input);
    if (init?.method === 'POST') {
      sent.push([url, JSON.parse(String(init.body))]);
      return new Response(JSON.stringify({ layer_id: 'own-satellite_plants', kind: 'satellite_plants' }));
    }
    if (url.endsWith('/days')) return new Response(JSON.stringify({ newest: '1 Jan', quick: [], days: [], note: '' }));
    if (answer && url.includes('land-maps?place=')) return answer(decodeURIComponent(url));
    const of = /\/other-|01\/77$/.test(decodeURIComponent(url)) ? ITS_TOO : /\/own-|land-maps\?place=/.test(url) ? ITS : FARM; // a place by its own layer, or by its name
    const rows = of.flatMap((layer) => {
      const key = keyOf(layer);
      const kind = landLayer(layer)?.kind ?? '';
      const row = { key: key?.scene, kind, name: NAMES[kind], says: '', ready: true, colours: COLOURS };
      return key ? [{ ...row, word: key.word, figure: key.value, at: 0.6 }] : [];
    });
    return new Response(JSON.stringify({ maps: rows }));
  });
});
afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
  window.innerWidth = 1024;
});

describe('one piece of land at a time, by its name', () => {
  it.each([390, 1280])('is the farm’s own at first, and says so without a button where there is no other land (%i px)', async (width) => {
    window.innerWidth = width;
    mount(<Screen start={FARM} />);
    await both('Whole farm', '0.63');
    expect(byButton(/Choose other land/)).toBeNull();
    expect(unnamedControls()).toEqual([]);
  });

  it('goes to a parcel from the key: the key, its tabs, the list and the map all turn to it, on the same kind of map', async () => {
    mount(<Screen start={[...FARM, ...ITS]} />);
    await both('Whole farm', '0.63');
    click(await findButton('Leaf water: Much of it, 0.22'));
    await both('Whole farm', '0.22');
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    await both('Parcel 5854', '0.35'); // leaf water of the parcel, not its plants
    await findButton('Plants: Much of it, 0.72'); // the tabs are the parcel's
    expect(byButton(/0\.63|0\.22/)).toBeNull(); // nothing of the farm's is left on the screen
    expect(went).toEqual([ITS[0].bounds]);
    await pick('Parcel 5854. Choose other land', /^Whole farm/);
    await both('Whole farm', '0.22');
  });

  it('is back on the farm when the map is: its button "Whole farm" turns the key, the tabs and the list as well', async () => {
    mount(<Screen start={[...FARM, ...ITS]} />);
    await both('Whole farm', '0.63');
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    click(await findButton('Leaf water: Much of it, 0.35'));
    await both('Parcel 5854', '0.35');
    const round = await findButton('The round button of the map');
    click(round);
    await both('Whole farm', '0.22'); // the farm's leaf water, as leaf water is what was looked at
    click(round);
    await both('Whole farm', '0.22'); // pressed on the farm, it changes nothing
  });

  it('puts no map back that a person put away, and leaves no colours of other land on the map where the farm has none', async () => {
    mount(<Screen start={[...FARM, ...ITS]} />);
    await both('Whole farm', '0.63');
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    await both('Parcel 5854', '0.72');
    const pressed = () => document.querySelector<HTMLElement>('[data-testid="list"] button[aria-pressed="true"]');
    click(pressed() as HTMLElement); // the parcel's map is put away
    await vi.waitFor(() => expect(pressed()).toBeNull());
    click(await findButton('The round button of the map'));
    await vi.waitFor(() => expect(words('list')).toMatch(/^Whole farm/));
    expect(pressed()).toBeNull();
    expect(words('key')).toBe('');
    unmountAll();
    localStorage.clear();
    mount(<Screen start={[photo, ...ITS]} />); // a farm whose own maps are not made yet: its drone map is what shows first
    await vi.waitFor(() => expect(words('list')).toMatch(/^Whole farm/));
    expect(words('key')).toBe('');
    for (const back of ['The round button of the map', 'the list']) {
      await pick('Whole farm. Choose other land', /^Parcel 5854/);
      await both('Parcel 5854', '0.72');
      if (back === 'the list') await pick('Parcel 5854. Choose other land', /^Whole farm/);
      else click(await findButton(back));
      await vi.waitFor(() => expect(words('list')).toMatch(/^Whole farm/));
      await vi.waitFor(() => expect(words('key')).toBe(''));
    }
  });

  it('tells two parcels of one number apart in the menu', async () => {
    const other = land('parcel:9/01/02/03/5854', 'satellite_plants', '0.41');
    mount(<Screen start={[...FARM, ...ITS, { ...other, id: 'other' }]} />);
    (await findButton('Whole farm. Choose other land')).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    await findRole('menuitem', /9\/01\/01\/01\/5854/);
    await findRole('menuitem', /9\/01\/02\/03\/5854/);
  });

  it('reads the field whose card is open, by its name, and the farm by the farm’s where the field has no figure of its own', async () => {
    const own: OwnLand = { name: 'Field 7', photo: 'photo', on_map: { satellite_plants: '0.31' }, drawn: { satellite_plants: 0.2 } };
    mount(<Screen start={FARM} own={own} />);
    await vi.waitFor(() => expect(words('key')).toMatch(/^Field 7/));
    for (const said of ['0.31', 'Little of it']) expect(words('key')).toContain(said); // its own level, not the farm's "Much of it"
    expect(words('key')).not.toContain('0.63');
    await findButton('Plants: 0.31');
    click(await findButton('Leaf water of the whole farm: Much of it, 0.22'));
    await vi.waitFor(() => expect(words('key')).toMatch(/^Whole farm/));
    expect(words('key')).toContain('0.22');
  });

  it('gives a tapped parcel its own maps at one press, and speaks of it from then on', async () => {
    mount(<Screen start={FARM} open="5854" />);
    click(await findButton('See its plants, water and soil'));
    await both('Parcel 5854', '0.72');
    expect(sent).toEqual([['/api/maps/M1/land-maps', { place: PARCEL, key: 'plants' }]]);
    await vi.waitFor(() => expect(byButton('See its plants, water and soil')).toBeNull());
  });

  it('shows the maps a parcel has already without asking for them, and offers none to who may only look', async () => {
    mount(<Screen start={[...FARM, ...ITS]} open="5854" mayEdit={false} />);
    click(await findButton('See its plants, water and soil'));
    await vi.waitFor(() => expect(words('key')).toMatch(/^Parcel 5854/));
    expect(sent).toEqual([]);
    unmountAll();
    localStorage.clear();
    mount(<Screen start={FARM} open="5854" mayEdit={false} />);
    await findText('Whole farm');
    expect(byButton(/See its plants/)).toBeNull();
  });

  it('says why a parcel has none', async () => {
    const answers = fetchMock.getMockImplementation();
    fetchMock.mockImplementation(async (input, init) =>
      init?.method === 'POST'
        ? new Response(JSON.stringify({ detail: 'Parcel 5854 is too small for the satellite.' }), { status: 422 })
        : (answers?.(input, init) as Promise<Response>),
    );
    mount(<Screen start={FARM} open="5854" />);
    click(await findButton('See its plants, water and soil'));
    await findText('Too small for the satellite.'); // its name is said above it
    await vi.waitFor(() => expect(words('key')).toMatch(/^Whole farm/)); // and the key stays the farm's
  });

  it('names the land on the one line a phone has left under a sheet', async () => {
    window.innerWidth = 390;
    const tall = window.innerHeight;
    window.innerHeight = 667; // too short for more than the line
    mount(<Screen start={[...FARM, ...ITS]} />);
    await findButton(/^Legend: Whole farm\. Plants/);
    window.innerHeight = tall;
    expect(words('key')).toContain('Whole farm, plants');
    expect(byText('1 Jan 2027')).not.toBeNull();
  });

  it('knows each land by its short name', () => {
    const second: MapLayer = { ...photo, id: 'second', name: 'Cyampirita' };
    expect(['photo', PARCEL, 'cell:Karongi:Ruganda:Kivumu', 'district:Karongi'].map((one) => landCalled(one, FARM))).toEqual([
      'Whole farm',
      'Parcel 5854',
      'Kivumu cell',
      'Karongi district',
    ]);
    expect(landCalled('second', [...FARM, second])).toBe('Cyampirita'); // two farms: each by the name of its photo
  });
});

// Roger, 2027-01-02: "that button should be right there in Sage Panel so that it would be easy to spot for users and continue talking
// with Sage in that regard".
describe('the land a question to Sage is about, over the question box', () => {
  const strip = () => words('sage');
  const onIt = () => document.querySelector('[data-testid="sage"] button[aria-pressed="true"]')?.textContent;

  it('has the opened parcel’s name, its size and its maps with their figures; one tap shows one, and all speak of that parcel', async () => {
    mount(<Screen start={FARM} open="5854" sage />);
    await findButton('Plants: Much of it, 0.72');
    expect(strip()).toMatch(/^Parcel 58540\.27 ha/);
    expect(strip()).toContain('Tap one to see it on the map.');
    expect(onIt()).toBeUndefined(); // the farm's map is still what shows
    await vi.waitFor(() => expect(words('key')).toMatch(/^Whole farm/));
    click(await findButton('Plants: Much of it, 0.72'));
    await both('Parcel 5854', '0.72');
    await vi.waitFor(() => expect(onIt()).toBe('Plants0.72'));
    expect(strip()).toContain('Much of it');
    expect(sent).toEqual([['/api/maps/M1/land-maps', { place: PARCEL, key: 'plants' }]]);
    expect(went).toContain('seen');
    expect(unnamedControls()).toEqual([]);
  });

  it('follows the map: the land chosen in the key stands over the box, and the farm has no strip', async () => {
    mount(<Screen start={[...FARM, ...ITS]} sage />);
    await both('Whole farm', '0.63');
    expect(strip()).toBe('');
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    await vi.waitFor(() => expect(strip()).toMatch(/^Parcel 5854/));
    await vi.waitFor(() => expect(onIt()).toBe('Plants0.72'));
    click(await findButton('Leave Parcel 5854'));
    await vi.waitFor(() => expect(strip()).toBe(''));
    await both('Whole farm', '0.63');
  });

  it('speaks of one parcel: opening another one takes the map of the first away, and the farm is back in the key', async () => {
    mount(<Screen start={[...FARM, ...ITS]} sage />);
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    await both('Parcel 5854', '0.72');
    click(await findButton('Tap on 77'));
    await vi.waitFor(() => expect(strip()).toMatch(/^Parcel 77/));
    await both('Whole farm', '0.63');
  });

  it('shows the other parcel’s own map in its place where it has one here, and nothing where neither it nor the farm has', async () => {
    mount(<Screen start={[...FARM, ...ITS, ...ITS_TOO]} sage />);
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    await both('Parcel 5854', '0.72');
    click(await findButton('Tap on 77'));
    await both('Parcel 77', '0.41');
    expect(strip()).toMatch(/^Parcel 77/);
    unmountAll();
    localStorage.clear();
    mount(<Screen start={[photo, ...ITS]} sage />);
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    await both('Parcel 5854', '0.72');
    click(await findButton('Tap on 77'));
    await vi.waitFor(() => expect(strip()).toMatch(/^Parcel 77/));
    await vi.waitFor(() => expect(words('key')).toBe(''));
    expect(words('list')).not.toContain('5854');
  });

  // found by the TLA+ model of this screen (2027-01-02), which tries every order of taps and answers
  it('keeps the map that shows until the one just made is in the map’s list', async () => {
    mount(<Screen start={FARM} open="5854" sage late />);
    click(await findButton('Plants: Much of it, 0.72'));
    await vi.waitFor(() => expect(went).toContain('made'));
    await both('Whole farm', '0.63'); // the farm's went away at once, and the map was bare until the list came
    click(await findButton('The list comes'));
    await both('Parcel 5854', '0.72');
  });

  it('is the farm’s again after "Whole farm", also when a parcel’s map was still on its way', async () => {
    mount(<Screen start={FARM} open="5854" sage late />);
    click(await findButton('Plants: Much of it, 0.72'));
    await vi.waitFor(() => expect(went).toContain('made'));
    click(await findButton('The round button of the map'));
    await vi.waitFor(() => expect(strip()).toBe(''));
    click(await findButton('The list comes'));
    await findButton('Whole farm. Choose other land'); // it is there to be chosen, and no more
    await both('Whole farm', '0.63');
    expect(strip()).toBe('');
  });

  it('closes the open parcel when the key is taken to another one', async () => {
    mount(<Screen start={[...FARM, ...ITS, ...ITS_TOO]} sage />);
    click(await findButton('Tap on 77'));
    await vi.waitFor(() => expect(strip()).toMatch(/^Parcel 77/));
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    await both('Parcel 5854', '0.72');
    await vi.waitFor(() => expect(strip()).toMatch(/^Parcel 5854/));
  });

  it('leaves an opened parcel too: the next question is about the whole map again', async () => {
    mount(<Screen start={FARM} open="5854" sage />);
    click(await findButton('Leave Parcel 5854'));
    await vi.waitFor(() => expect(strip()).toBe(''));
    await both('Whole farm', '0.63');
  });

  it('takes nobody back who went on while a map was being made', async () => {
    const before = fetchMock.getMockImplementation();
    let made: () => void = vi.fn();
    fetchMock.mockImplementation((input, init) =>
      init?.method === 'POST'
        ? new Promise((done) => {
            made = () => done(new Response(JSON.stringify({ layer_id: 'own-satellite_plants', kind: 'satellite_plants' })));
          })
        : (before?.(input, init) as Promise<Response>),
    );
    mount(<Screen start={FARM} open="5854" sage />);
    click(await findButton('Plants: Much of it, 0.72'));
    click(await findButton('Leave Parcel 5854'));
    await vi.waitFor(() => expect(strip()).toBe(''));
    made();
    await vi.waitFor(() => expect(byButton('Whole farm. Choose other land')).not.toBeNull()); // the parcel's map has come
    await both('Whole farm', '0.63');
    expect(strip()).toBe('');
  });

  it('names the five maps while the satellite is read, and shows each figure as it comes', async () => {
    const row = (key: string, name: string, more: object) => ({
      ...{ key, name, kind: key === 'slope' ? 'land_slope' : `satellite_${key}`, says: '', ready: false, colours: COLOURS },
      ...more,
    });
    let slope: object = { making: true };
    answer = () => new Response(JSON.stringify({ maps: [row('plants', 'Plants', { making: true }), row('slope', 'Slope', slope)] }));
    mount(<Screen start={FARM} open="5854" sage />);
    await findText('Reading the satellite…');
    for (const name of ['Plants', 'Slope']) expect((await findButton(name)).hasAttribute('disabled')).toBe(false); // a tap waits for it
    slope = { ready: true, word: 'Steep slope', figure: '21%', at: 0.5 };
    await vi.waitFor(() => expect(byButton('Slope: Steep slope, 21%')).not.toBeNull(), { timeout: 4000 });
    expect(strip()).not.toContain('Reading the satellite…');
  });

  it('says that its neighbours are in the figure of a small parcel', async () => {
    const plants = {
      key: 'plants',
      kind: 'satellite_plants',
      name: 'Plants',
      says: '',
      ready: true,
      colours: COLOURS,
      word: 'Green plants',
    };
    const row = { ...plants, figure: '0.56', when: '1 Jan', mixed: 'mixed with its neighbours' };
    answer = () =>
      new Response(JSON.stringify({ maps: [row, { ...row, key: 'slope', kind: 'land_slope', name: 'Slope', mixed: undefined }] }));
    mount(<Screen start={FARM} open="5854" sage size={310} />);
    await findButton('Plants: Green plants, 0.56, 1 Jan');
    expect(strip()).toContain('Newest from the satellite, mixed with its neighbours.');
  });

  it.each([
    [74, 'Too small for the satellite, which sees squares of 10 by 10 m.'], // the page knows by its size and asks nobody
    [179, 'Too narrow for the satellite: most of it is the neighbours’ land.'],
  ])('says why a parcel of %i m² has none, once under its name, and still takes a question about it', async (size, why) => {
    const asked = vi.fn();
    answer = (url) => {
      asked(url);
      return new Response(JSON.stringify({ detail: `Parcel 9/01/01/01/5854 is ${why.charAt(0).toLowerCase()}${why.slice(1)}` }), {
        status: 422,
      });
    };
    mount(<Screen start={FARM} open="5854" sage size={size} />);
    await findText(why);
    expect(strip()).toBe(`Parcel 58540.27 ha${why}`);
    expect(asked).toHaveBeenCalledTimes(size < 100 ? 0 : 1);
    expect([...document.querySelectorAll('[data-testid="sage"] button')].map((one) => one.getAttribute('aria-label'))).toEqual([
      'Leave Parcel 5854',
    ]);
  });

  it('says the day that was chosen for the map that shows, and the newest of the others', async () => {
    mount(<Screen start={[...FARM, ...ITS]} sage day={{ word: 'Little of it', figure: '0.41', when: '29 Nov', at: 0.2 }} />);
    await pick('Whole farm. Choose other land', /^Parcel 5854/);
    await vi.waitFor(() => expect(onIt()).toBe('Plants0.41'));
    expect(strip()).toContain('Little of it, 29 Nov');
    await findButton('Leaf water: Much of it, 0.35');
  });
});
