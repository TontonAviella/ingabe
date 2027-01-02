import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { landLayer } from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';
import { findBy } from '@/test/dom';
import { CELL, CELLS, FARM, ITS, ITS_TOO, OTHER, PARCEL, photo, SECOND } from '@/test/madeUpFarm';
import { onScreen } from '@/test/outside';
import {
  begin,
  button,
  choose,
  closePage,
  json,
  key,
  layersAre,
  list,
  openPage,
  openParcel,
  openTool,
  press,
  sage,
  says,
  server,
  settled,
  strip,
  tool,
} from '@/test/wholePage';

// Roger, 2027-01-02: "there's no messy for Users to confuse Cards on different parcels". On the real page, whatever was pressed before: the
// colours on the map, the key, the list under Layers, the buttons over the question box, the open card and the question speak of one land.

vi.hoisted(() => localStorage.setItem('ingabe.oneDrawer', '1'));
vi.mock('sonner', () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), info: vi.fn(), loading: vi.fn(), dismiss: vi.fn() }),
}));
vi.mock('@mundi/ee', () => {
  const ask = vi.fn();
  return { apiFetch: ask, fetchMaybeAuth: ask, useIsReady: () => true, useIsSignedOut: () => false, useNoAnswer: () => false };
});
vi.mock('maplibre-gl', async () => (await import('@/test/outside')).madeUpMapLibre());
vi.mock('react-use-websocket', async () => (await import('@/test/outside')).madeUpLine());

beforeEach(() => localStorage.clear());
afterEach(closePage);

const WHOLE = /^Whole (farm|map)$/;
const field7 = async () => {
  await openTool('fields');
  await press(/^Field 7/, tool('fields'));
};
const ITS_OWN: Record<string, string> = { '0.63': '0.31', '0.22': '0.11' }; // Field 7's figures on its farm's maps
const landOf = (one: string) => one.replace(/ (0\.\d\d|null)$/, '');
const isFarm = (name: string) => !/^(Parcel|Field)|cell$/.test(name);

/** What has to hold at every moment, whoever pressed what before. */
function together(after: string) {
  const { key, list, strip, question, card, drawn } = says();
  const lands = [...new Set(drawn.map(landOf))];
  const place = lands.find((land) => !isFarm(land)) ?? null;
  const whole = `${after}: ${JSON.stringify(says())}`;
  expect(lands.length, `one map at a time, or two farms' side by side, ${whole}`).toBe(drawn.length);
  if (place) expect(lands, `no farm's beside a place's, ${whole}`).toEqual([place]);
  // the key explains what lies on the map, each by its own land's name and figure; an open field reads its own on its farm's map
  const farmOf7 = server.layers.length > 0 && lands.find((land) => land === 'Whole farm' || land === photo.name);
  const read = drawn.map((one) => (card === 'Field 7' && landOf(one) === farmOf7 ? `Field 7 ${ITS_OWN[one.slice(-4)]}` : one));
  if (window.innerWidth > 768) expect([...key].sort(), `the key, ${whole}`).toEqual([...read].sort());
  else expect(read.length > 0 ? read : [undefined], `the key's one line, ${whole}`).toContain(key[0]);
  // the list is the same land's, and shows as pressed the map that lies there
  const spoken = key.length > 0 && (landOf(key[0]) === 'Field 7' ? farmOf7 : landOf(key[0]));
  if (spoken) expect([list], `the list, ${whole}`).toEqual(drawn.filter((one) => landOf(one) === spoken));
  // a question is about the open card's land, else about the place whose map lies there; its name and its maps stand over the box
  expect(question, `the question, ${whole}`).toBe(card ?? place);
  const about = question && question !== 'Field 7' ? question : null;
  expect(strip && landOf(strip), `over the box, ${whole}`).toBe(about);
  if (strip) expect(strip, `over the box, ${whole}`).toBe(drawn.find((one) => landOf(one) === about) ?? `${about} null`);
  // an open parcel or field is never beside the colours of another one
  if (card?.startsWith('Parcel') && place?.startsWith('Parcel')) expect(place, whole).toBe(card);
  if (card === 'Field 7') expect(place, whole).toBeNull();
}

describe('one land at a time, on the whole page', () => {
  it('goes to the farm of a field that is opened while a parcel’s map lies there', async () => {
    begin([...FARM, ...ITS]);
    await openPage();
    await choose(/Parcel 5854/, key());
    expect(says()).toMatchObject({ key: ['Parcel 5854 0.72'], question: 'Parcel 5854', strip: 'Parcel 5854 0.72' });
    await field7();
    expect(says()).toMatchObject({ key: ['Field 7 0.31'], list: 'Whole farm 0.63', question: 'Field 7', strip: null });
    together('a field was opened');
  });

  it('closes the field when Sage, or the person, turns to other land, and asks about that one', async () => {
    begin([...FARM, ...ITS]);
    await openPage();
    for (const turn of [
      () => sage({ show_land_map: { photo: PARCEL, kind: 'satellite_plants' } }),
      () => choose(/Parcel 5854/, list()),
      () => openParcel('5854'),
    ]) {
      await field7();
      expect(says().card).toBe('Field 7');
      await turn();
      expect(says()).toMatchObject({ question: 'Parcel 5854' });
      expect(says().card).not.toBe('Field 7');
      together('other land was turned to');
    }
  });

  it('puts a map that Sage made on the map under its own name, also with a field open', async () => {
    begin(FARM);
    await openPage();
    await field7();
    await sage({ show_land_map: { photo: PARCEL, kind: 'satellite_plants' } }); // it is not in the map's list yet
    await layersAre([...FARM, ...ITS]);
    expect(says()).toMatchObject({ key: ['Parcel 5854 0.72'], question: 'Parcel 5854', card: null });
    together('her map came');
  });

  it('opens the parcel Sage shows, also where her message and its end arrive together', async () => {
    begin(FARM);
    await openPage();
    await openParcel('5854');
    expect(says()).toMatchObject({ card: 'Parcel 5854', question: 'Parcel 5854' });
  });

  it('does not take back to Sage’s parcel somebody who went on while it was read', async () => {
    begin(FARM);
    await openPage();
    let read = (): void => undefined;
    server.answers.push(async (_, url) => {
      if (url.includes('by-number')) await new Promise<void>((done) => (read = done));
      return null;
    });
    void openParcel('5854');
    await openTool('fields');
    button(/^Field 7/, tool('fields'))?.click();
    await findBy(() => says().card, 'the field');
    read();
    await settled();
    expect(says()).toMatchObject({ card: 'Field 7', question: 'Field 7' });
  });

  it('names both farms where two lie side by side, and speaks first of the one that was chosen', async () => {
    begin([...FARM, ...SECOND]);
    await openPage();
    expect(says()).toMatchObject({ key: ['Murambi 0.63', 'Cyampirita 0.51'], list: 'Murambi 0.63' });
    await choose(/Cyampirita/, key());
    expect(says()).toMatchObject({ key: ['Cyampirita 0.51', 'Murambi 0.63'], list: 'Cyampirita 0.51' });
    await press(/^Leaf water/, key());
    expect(says()).toMatchObject({ key: ['Cyampirita 0.18', 'Murambi 0.63'], list: 'Cyampirita 0.18' });
  });

  it('says on the one line of a phone the farm that was chosen, and its own figure', async () => {
    begin([...FARM, ...SECOND], 390);
    await openPage();
    await choose(/Cyampirita/, key());
    expect(says()).toMatchObject({ key: ['Cyampirita 0.51'], list: 'Cyampirita 0.51' });
    await press(/^Leaf water/, key());
    expect(says()).toMatchObject({ key: ['Cyampirita 0.18'], list: 'Cyampirita 0.18' });
  });

  it('speaks of the farm whose map still lies there when the other one’s is put away', async () => {
    begin([...FARM, ...SECOND]);
    await openPage();
    await openTool('layers');
    await press(/^Plants/, list());
    expect(says()).toMatchObject({ key: ['Cyampirita 0.51'], list: 'Cyampirita 0.51', drawn: ['Cyampirita 0.51'] });
  });

  it('does not draw the map of a farm whose drone photo was taken off, nor call it the whole farm', async () => {
    begin([...FARM, ...SECOND]);
    await openPage();
    await layersAre([...FARM.slice(1), ...SECOND]);
    expect(says()).toMatchObject({ key: ['Whole farm 0.51'], list: 'Whole farm 0.51', drawn: ['Whole farm 0.51'] });
  });

  it('is back on the whole farm from an open field: the view, the key and the question', async () => {
    begin(FARM);
    await openPage();
    await field7();
    await press(WHOLE);
    expect(says()).toMatchObject({ key: ['Whole farm 0.63'], question: null, card: null });
  });

  it('brings every farm back that had given way to a parcel, and none that a person had put away', async () => {
    begin([...FARM, ...SECOND, ...ITS]);
    await openPage();
    await choose(/Parcel 5854/, key());
    await press(WHOLE);
    expect(says().drawn).toEqual(['Murambi 0.63', 'Cyampirita 0.51']);
    await openTool('layers');
    await press(/^Plants/, list());
    expect(says().drawn).toEqual(['Cyampirita 0.51']);
    await choose(/Parcel 5854/, key());
    await press(WHOLE);
    expect(says().drawn).toEqual(['Cyampirita 0.51']);
  });

  it('keeps the only map there is when "Whole map" is pressed, also after the page is loaded again', async () => {
    begin(ITS);
    await openPage();
    await press(WHOLE);
    expect(says().key).toEqual(['Parcel 5854 0.72']);
    closePage();
    begin(ITS);
    await openPage();
    expect(says().key).toEqual(['Parcel 5854 0.72']);
  });

  it('opens a third parcel on a map without a farm, and leaves it open', async () => {
    begin([...ITS_TOO, ...ITS]);
    await openPage();
    await openParcel('99');
    expect(says()).toMatchObject({ card: 'Parcel 99', question: 'Parcel 99', strip: 'Parcel 99 null', drawn: [] });
  });

  it('keeps what was chosen in one project out of the next', async () => {
    begin([...FARM, ...CELLS]);
    await openPage('P1');
    await choose(/Kivumu/, key());
    closePage();
    begin([...FARM, ...CELLS]);
    await openPage('P2');
    expect(says().key).toEqual(['Whole farm 0.63']);
    closePage();
    begin([...FARM, ...CELLS]);
    await openPage('P1');
    expect(says().key).toEqual(['Kivumu cell 0.47']);
  });
});

describe('what the server says of a parcel’s maps', () => {
  it('stands over the question box whoever asks for it: also once one of them was put on the map', async () => {
    begin(FARM);
    await openPage();
    await openTool('sage');
    await openParcel('5854');
    expect(button(/^Plants: .*0\.72$/, strip())).toBeDefined();
    await press(/^Plants/, strip());
    await new Promise((done) => setTimeout(done, 100));
    expect(says()).toMatchObject({ strip: 'Parcel 5854 0.72', key: ['Parcel 5854 0.72'] });
    expect(document.body.textContent).not.toMatch(/queryFn/);
  });

  it('shows the land again when the button of the map that lies there is pressed once more: the map can have been moved away', async () => {
    begin([...FARM, ...ITS]);
    await openPage();
    await openTool('sage');
    await openParcel('5854');
    await press(/^Plants/, strip());
    for (const again of [1, 2]) {
      const looked = onScreen.looked.length;
      await press(/^Plants/, strip());
      expect(onScreen.looked.length, `press ${again}`).toBe(looked + 1);
      expect(says()).toMatchObject({ key: ['Parcel 5854 0.72'], strip: 'Parcel 5854 0.72', question: 'Parcel 5854' });
    }
  });

  it('is why it can have none, at once, and is asked for again by itself when the satellites could not be reached', async () => {
    begin(FARM);
    const later: (() => void)[] = []; // what the page does again and again, each minute
    const each = window.setInterval;
    vi.spyOn(globalThis, 'setInterval').mockImplementation(((does: () => void, ms: number) =>
      ms === 60_000 ? later.push(does) : each(does, ms)) as unknown as typeof setInterval);
    let away = true;
    server.answers.push((_, url) =>
      away && url.includes('place=') ? json({ detail: 'The satellites cannot be asked just now.' }, 503) : null,
    );
    await openPage();
    await openTool('sage');
    await openParcel('5854');
    expect(strip()?.textContent).toContain('The satellites cannot be asked just now.');
    away = false;
    for (const does of later) does();
    await settled();
    vi.restoreAllMocks();
    expect(button(/^Plants: .*0\.72$/, strip())).toBeDefined();
  });
});

describe('whoever works with keys', () => {
  const on = () => document.activeElement?.getAttribute('aria-label') ?? document.activeElement?.textContent;

  it('is taken from the strip to the question box, and from a parcel’s card to the key', async () => {
    begin(FARM);
    // (without a field: its row in the panel that is put away would take the focus here, where nothing is out of sight)
    server.answers.push((_, url) =>
      url.endsWith('/field-taps') ? json({ prepared: true, windows: 4, kept: [], crop_options: [] }) : null,
    );
    await openPage();
    await openTool('fields');
    await openParcel('5854');
    await press(/^See its plants/, document, true);
    expect(on()).toBe('Parcel 5854. Choose other land');
    await openTool('sage');
    await press(/^Leave Parcel 5854$/, document, true);
    expect(on()).toBe('Ask Sage');
  });

  it('stays in the list when the land in it is another one, or its maps are taken off the map', async () => {
    begin([...FARM, ...ITS]);
    await openPage();
    await openTool('layers');
    await choose(/Parcel 5854/, list());
    expect(on()).toBe('Parcel 5854. Choose other land');
    await press(/^Take Parcel 5854 off this map$/, document, true);
    expect(says()).toMatchObject({ key: ['Whole farm 0.63'], list: 'Whole farm 0.63' });
    expect(list()?.contains(document.activeElement)).toBe(true);
  });
});

/** The same order on every run (mulberry32), so a failure can be looked at again by its seed. */
function dice(seed: number) {
  let a = seed;
  return <T,>(of: readonly T[]): T => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return of[((t ^ (t >>> 14)) >>> 0) % of.length];
  };
}

describe('whatever is pressed, in any order', () => {
  const MAPS: Record<string, MapLayer[]> = {
    'a farm and two parcels': [...FARM, ...ITS, ...ITS_TOO],
    'two farms, two parcels and a cell': [...FARM, ...SECOND, ...ITS, ...CELLS, ...ITS_TOO],
    'two parcels and a cell, no farm': [...CELLS, ...ITS, ...ITS_TOO],
  };
  it.each(Object.keys(MAPS).flatMap((map) => [1, 2, 3].map((seed) => [map, seed] as const)))(
    'all speak of the same land: %s (taps %i)',
    async (map, seed) => {
      const roll = dice(seed);
      const before: string[] = [];
      begin(MAPS[map]);
      await openPage();
      together('opened');
      const places = { 'Parcel 5854': PARCEL, 'Parcel 77': OTHER, 'Kivumu cell': CELL };
      const kindsOf = (of: string) =>
        server.layers.flatMap((layer) => (landLayer(layer)?.photo === of ? [landLayer(layer)?.kind ?? ''] : []));
      const steps: Record<string, () => Promise<unknown>> = {
        parcel: async () => {
          const number = roll(['5854', '77', '99']);
          await openParcel(number);
          expect(says(), 'what was opened is what is asked about').toMatchObject({
            card: `Parcel ${number}`,
            question: `Parcel ${number}`,
          });
        },
        field: async () => {
          await openTool('fields');
          if (!button(/^Field 7/, tool('fields'))) return;
          await press(/^Field 7/, tool('fields'));
          expect(says().question, 'what was opened is what is asked about').toBe('Field 7');
        },
        'other land': async () => {
          const where = roll([key(), list()]);
          if (!where || !button(/Choose other land$/, where)) return;
          const name = roll([...new Set(server.layers.flatMap((one) => (landLayer(one) ? [one.name.split(' - ')[1]] : [])))]);
          await choose(new RegExp(name === photo.name && !map.startsWith('two farms') ? 'Whole farm' : name), where);
          expect(says().list, 'the land that was chosen is spoken of').toMatch(
            new RegExp(`^${name === photo.name && !map.startsWith('two farms') ? 'Whole farm' : name} `),
          );
        },
        whole: async () => {
          await press(WHOLE);
          expect(says().card, 'nothing is open').toBeNull();
          if (!map.endsWith('no farm')) expect(says().question, 'the farm is asked about').toBeNull();
        },
        leave: async () => {
          const { question } = says();
          if (!strip()) return;
          await press(/^Leave /, strip());
          expect(says().question, 'the land that was left').not.toBe(question);
        },
        'a map over the box': async () => {
          const one = [...(strip()?.querySelectorAll('button[aria-pressed="false"]') ?? [])].map((b) => b.getAttribute('aria-label') ?? '');
          if (one.length === 0) return;
          const [{ question }, name] = [says(), roll(one)];
          await press(new RegExp(`^${name.split(':')[0]}`), strip());
          expect(says(), 'its own map shows').toMatchObject({ question, drawn: [`${question} ${name.slice(-4)}`] });
        },
        'a map in the list': async () => {
          const all = [...(list()?.querySelectorAll<HTMLButtonElement>('button[aria-pressed]:enabled') ?? [])];
          if (all.length === 0) return;
          await openTool('layers');
          const one = roll(all);
          const was = one.getAttribute('aria-pressed');
          one.click();
          await settled();
          if (one.isConnected && was === 'false') expect(one.getAttribute('aria-pressed'), 'the map that was pressed').toBe('true');
        },
        'Sage shows a map': async () => {
          const name = roll(Object.keys(places) as (keyof typeof places)[]);
          const kinds = kindsOf(places[name]);
          if (kinds.length === 0) return;
          await sage({ show_land_map: { photo: places[name], kind: roll(kinds) } });
          expect(says().question, 'the land Sage shows').toBe(name);
        },
        reload: async () => {
          closePage();
          begin(server.layers);
          await openPage();
        },
      };
      for (let tap = 0; tap < 30; tap++) {
        const step = roll([...Object.keys(steps), 'parcel', 'field', 'other land']);
        before.push(step);
        try {
          await steps[step]();
          together(step);
        } catch (why) {
          throw new Error(`after ${before.join(', ')}\n${JSON.stringify(says())}\n${why instanceof Error ? why.message : why}`);
        }
      }
    },
    60_000,
  );
});
