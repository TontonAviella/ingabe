import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  drawerPadding,
  keyOnMap,
  MapDrawer,
  MapDrawerProvider,
  type Tool as MapTool,
  stripCovers,
  ToolSlot,
  useCardGivesWay,
  useCardPlace,
  useMapAboveSheet,
  useMapDrawer,
  useRoomForKey,
} from '@/components/MapDrawer';
import { click, findButton, mount, unmountAll } from '@/test/dom';

const LIST = ['Plot 1', 'Plot 2'];

/** A tool with a list, and a card in its place when one of it is opened. */
function Tool() {
  const [open, setOpen] = useState<string | null>(null);
  useCardPlace('fields', open);
  if (open)
    return (
      <button type="button" onClick={() => setOpen(null)}>
        {`Back from ${open}`}
      </button>
    );
  return LIST.map((name) => (
    <button key={name} type="button" onClick={() => setOpen(name)}>
      {name}
    </button>
  ));
}

/** A place of this map is named by how far down the screen it is before the map moves. */
const HIGH = 150;
const MIDDLE = 400;
const LOW = 700;

function Screen({ map }: { map: MLMap }) {
  const drawer = useMapDrawer();
  const [thing, setThing] = useState<number | null>(null); // tapped on the map, with its card open
  useMapAboveSheet({ current: map }, drawer.active ?? (thing === null ? null : 'card'), thing === null ? null : [0, thing]);
  const tap = (place: number | null) => {
    setThing(place);
    if (place !== null) drawer.close(); // as a tap on a thing does on a phone
  };
  return (
    <MemoryRouter>
      <MapDrawerProvider drawer={drawer}>
        <MapDrawer drawer={drawer} />
        <ToolSlot tool="fields">
          <Tool />
        </ToolSlot>
        <button type="button" onClick={() => tap(HIGH)}>
          High thing
        </button>
        <button type="button" onClick={() => tap(MIDDLE)}>
          Middle thing
        </button>
        <button type="button" onClick={() => tap(LOW)}>
          Low thing
        </button>
        <button type="button" onClick={() => tap(null)}>
          Close its card
        </button>
      </MapDrawerProvider>
    </MemoryRouter>
  );
}

/** A map that knows how far it has gone up. It moves as MapLibre does: a move is on its way until it has arrived; another one,
 * or a finger, stops it where it is, and its end is told before the other has begun; a pan asks its own easing how far along
 * it is, except where the reader wants no animation (`still`): there it arrives at once. */
function fakeMap({ still = false } = {}) {
  let then: (() => void)[] = [];
  let way: ((time: number) => void) | null = null;
  const end = () => {
    way = null;
    const due = then;
    then = [];
    for (const next of due) next();
  };
  const move = (by: number, easing = (time: number) => time) => {
    if (way) end();
    const from = map.up;
    way = (time) => {
      map.up = from + by * (still ? 1 : easing(time));
    };
    if (still) map.stop(1);
  };
  const map = {
    up: 0,
    isMoving: () => way !== null,
    panBy: ([, by]: [number, number], { easing }: { easing?: (time: number) => number }) => move(by, easing),
    fitBounds: (up: number) => move(up - map.up),
    project: ([, place]: [number, number]) => ({ x: 0, y: place - map.up }),
    once: (_: string, next: () => void) => then.push(next),
    off: (_: string, next: () => void) => {
      then = then.filter((t) => t !== next);
    },
    /** A finger on the map after this part of the time a move takes. */
    stop: (time: number) => {
      way?.(time);
      end();
    },
  };
  return map;
}
const show = (map: ReturnType<typeof fakeMap>) => mount(<Screen map={map as unknown as MLMap} />);
const press = async (name: string) => click(await findButton(name));
const settled = () => new Promise((resolve) => setTimeout(resolve, 0)); // React has done what the press asked for
/** The map has arrived, and nothing is left to do. How far up it stands. */
const arrived = async (map: ReturnType<typeof fakeMap>) => {
  await settled();
  while (map.isMoving()) {
    map.stop(1);
    await settled();
  }
  return Math.round(map.up);
};
/** Presses these one after another, each once the map has arrived. */
const after = async (map: ReturnType<typeof fakeMap>, ...names: string[]) => {
  for (const name of names) {
    await press(name);
    await arrived(map);
  }
  return Math.round(map.up);
};
const wide = window.innerWidth;
const tall = window.innerHeight;
const screenOf = (width: number, height: number) => Object.assign(window, { innerWidth: width, innerHeight: height });

beforeEach(() => localStorage.setItem('ingabe.oneDrawer.tool', 'none'));
afterEach(() => {
  unmountAll();
  localStorage.clear();
  screenOf(wide, tall);
});

describe('a card in the place of a list', () => {
  it('is read from its top, and the list comes back where it was left', async () => {
    show(fakeMap());
    await press('Fields');
    await findButton('Plot 2');
    const box = document.querySelector<HTMLElement>('[data-tool=fields]') as HTMLElement;
    const scrollTo = (top: number, height = 1000) => {
      Object.defineProperty(box, 'scrollHeight', { value: height, configurable: true });
      box.scrollTop = top;
      box.dispatchEvent(new Event('scroll'));
    };
    scrollTo(240);
    scrollTo(90, 500); // the page itself, as the list makes way for something shorter: not the reader
    await press('Plot 2');
    await findButton('Back from Plot 2');
    expect(box.scrollTop).toBe(0);
    scrollTo(30); // reading down the card does not move the list
    await press('Back from Plot 2');
    await findButton('Plot 1');
    expect(box.scrollTop).toBe(240);
  });
});

describe('the map on a phone', () => {
  beforeEach(() => screenOf(375, 812));

  it('goes up as a sheet opens over its lower half, and comes back when it closes', async () => {
    const map = fakeMap();
    show(map);
    expect(await after(map, 'Fields')).toBe(183);
    expect(await after(map, 'Layers')).toBe(183); // another tool in the same sheet
    expect(await after(map, 'Close the drawer')).toBe(0);
  });

  it('ends where it belongs however quickly the sheet is opened and closed', async () => {
    const map = fakeMap();
    show(map);
    for (const name of ['Fields', 'Close the drawer', 'Fields']) await press(name); // while it is still on its way
    expect(await arrived(map)).toBe(183);
    for (const name of ['Close the drawer', 'Fields', 'Close the drawer']) await press(name);
    expect(await arrived(map)).toBe(0);
  });

  it('comes back from where a finger stopped it', async () => {
    const map = fakeMap();
    show(map);
    for (let time = 0; time < 3; time++) {
      await press('Fields');
      await settled();
      map.stop(0.3);
      expect(map.up).toBeLessThan(183);
      expect(await after(map, 'Close the drawer')).toBe(0);
    }
  });

  it('goes up and comes back at once for a reader who wants no animation', async () => {
    const map = fakeMap({ still: true });
    show(map);
    expect(await after(map, 'Fields')).toBe(183);
    expect(await after(map, 'Close the drawer')).toBe(0);
  });

  it('waits for the last of several moves', async () => {
    const map = fakeMap();
    show(map);
    map.fitBounds(500);
    await press('Fields');
    await settled();
    map.fitBounds(1000); // zoomed, say, before the first has arrived
    await settled();
    map.fitBounds(1500);
    expect(await arrived(map)).toBe(1500 + 183);
    expect(await after(map, 'Close the drawer')).toBe(1500);
  });

  it('does not stir for a sheet that is closed again before the map has arrived, or just as it arrives', async () => {
    const map = fakeMap();
    show(map);
    map.fitBounds(500);
    for (const name of ['Fields', 'Close the drawer']) await press(name);
    await settled();
    map.stop(1);
    await settled();
    expect(map.isMoving()).toBe(false);
    map.fitBounds(1000);
    await press('Fields');
    const close = await findButton('Close the drawer');
    map.stop(1);
    click(close);
    await settled();
    expect(map.isMoving()).toBe(false);
    expect(map.up).toBe(1000);
  });

  it('is not taken back to a thing the reader has moved away from', async () => {
    const map = fakeMap();
    show(map);
    expect(await after(map, 'Middle thing')).toBe(183);
    for (const far of [3000, -3000]) {
      map.up = far;
      expect(await after(map, 'Fields', 'Layers')).toBe(far); // a sheet covers as much as the card did
      expect(await after(map, 'Close the drawer')).toBe(far);
    }
  });

  it('keeps a tapped thing in view above its card, wherever it was, and stands still from one thing to the next', async () => {
    const map = fakeMap();
    show(map);
    const shown = (place: number) => Math.round(map.project([0, place]).y);
    expect(await after(map, 'High thing')).toBeLessThan(183); // as far as keeps it under the map's name
    expect(shown(HIGH)).toBe(82);
    expect(await after(map, 'Middle thing')).toBe(183);
    expect(shown(MIDDLE)).toBe(217);
    expect(await after(map, 'Close its card')).toBe(0);
    await after(map, 'Low thing');
    expect(shown(LOW)).toBe(316); // just above the card
    expect(await after(map, 'Close its card')).toBe(0);
    // the sheet makes way for the card, which covers as much
    expect(await after(map, 'Fields', 'Middle thing')).toBe(183);
    expect(await after(map, 'Close its card')).toBe(0);
  });

  it('that was placed above an open sheet comes to the middle when the sheet closes', async () => {
    localStorage.setItem('ingabe.oneDrawer.tool', 'fields');
    const map = fakeMap();
    show(map);
    await findButton('Plot 1');
    await arrived(map);
    map.up = 0;
    expect(drawerPadding()?.bottom).toBe(496); // the farm is shown in what the sheet leaves free
    expect(await after(map, 'Close the drawer')).toBe(-183);
  });

  // Roger, 2026-12-24: the key of a map of the land is a drawing now, and the farm must be seen with it, not under it
  it('leaves the key of the land its room, whole or as one line, beside the farm on a wide screen and above it on a phone', () => {
    const room = () => [drawerPadding(false), drawerPadding(true)].map((one) => [one?.top, one?.right]);
    const without = room();
    keyOnMap(true);
    expect(room()).toEqual([
      [374, 20],
      [148, 20],
    ]);
    screenOf(375, 667); // too short for the farm under the whole key: one line and the other maps
    expect(room()).toEqual([
      [226, 20],
      [148, 20],
    ]);
    screenOf(1280, 800);
    expect(room()[0]).toEqual([60, 306]);
    screenOf(844, 390); // held sideways 4 px of height were left for the farm, and none with a sheet open
    for (const open of [false, true]) {
      const { top = 0, bottom = 0, left = 0, right = 0 } = drawerPadding(open) ?? {};
      expect([390 - top - bottom >= 80, 844 - left - right >= 400, left]).toEqual([true, true, 280]);
    }
    keyOnMap(false);
    screenOf(375, 812);
    expect(room()).toEqual(without);
  });

  // Roger, 2026-12-28: "we can't see parcel right"
  it('leaves a parcel over its strip most of the screen, with some of its neighbours, and moves for a card as before', () => {
    const [strip, card] = [drawerPadding('strip'), drawerPadding(true)];
    const high = (one: typeof strip) => 812 - (one?.top ?? 0) - (one?.bottom ?? 0);
    expect([high(strip), high(card)]).toEqual([468, 246]);
    expect([strip?.left, strip?.right]).toEqual([48, 48]);
    screenOf(740, 360); // held sideways the strip stands beside the parcel, with the rest under it too
    expect([stripCovers(false), stripCovers(true)]).toEqual(['strip', 'strip']);
    const { top = 0, bottom = 0, left = 0, right = 0 } = drawerPadding('strip') ?? {};
    expect([360 - top - bottom >= 150, 740 - left - right >= 300]).toEqual([true, true]);
    drawerPadding(false); // the map stands in the whole of it again
  });

  it('is left alone beside the drawer of a wide screen', async () => {
    screenOf(1280, 800);
    const map = fakeMap();
    show(map);
    expect(await after(map, 'Fields', 'Close the drawer', 'Low thing')).toBe(0);
  });
});

// Roger, 2026-12-24: switched on after the page had opened, the key lay over the farm until one tapped "Whole farm"
describe('a key that comes onto a map that stands already', () => {
  const FARM: [number, number, number, number] = [0, -500, 300, -100]; // west, south, east, north
  /** Longitude and latitude are pixels here: the farm is 300 by 400 of them, its top left corner at `left`, `top`. */
  function plainMap(left: number, top: number) {
    let arrive: (() => void) | null = null;
    const map = {
      fitBounds: vi.fn(),
      isMoving: () => arrive !== null,
      project: ([lon, lat]: [number, number]) => ({ x: left + lon, y: top - 100 - lat }),
      getContainer: () => ({ clientWidth: window.innerWidth, clientHeight: window.innerHeight }),
      getBearing: () => 0,
      getPitch: () => 0,
      once: (_: string, next: () => void) => {
        arrive = next;
      },
      off: vi.fn(),
    };
    return {
      map: map as unknown as MLMap,
      fit: map.fitBounds,
      start: () => map.once('', vi.fn()),
      end: () => {
        const next = arrive;
        arrive = null;
        next?.();
      },
    };
  }
  function Page({ map, box = FARM }: { map: MLMap; box?: typeof FARM | null }) {
    const [key, setKey] = useState(false);
    keyOnMap(key);
    useRoomForKey({ current: map }, key, box);
    return (
      <button type="button" onClick={() => setKey(!key)}>
        Switch the land map
      </button>
    );
  }
  beforeEach(() => screenOf(375, 812));
  afterEach(() => keyOnMap(false));

  it('moves the farm out from under it, once', async () => {
    const { map, fit } = plainMap(30, 200);
    mount(<Page map={map} />);
    await press('Switch the land map');
    await settled();
    expect(fit).toHaveBeenCalledTimes(1);
    expect(fit.mock.calls[0][0]).toEqual(FARM);
    expect(fit.mock.calls[0][1].padding.top).toBe(374);
    await press('Switch the land map'); // off again: nothing to make room for
    await settled();
    expect(fit).toHaveBeenCalledTimes(1);
  });

  it('leaves a farm that is clear of it, and a reader who has gone closer', async () => {
    screenOf(1280, 800);
    const clear = plainMap(100, 100);
    mount(<Page map={clear.map} />);
    await press('Switch the land map');
    await settled();
    expect(clear.fit).not.toHaveBeenCalled();
    unmountAll();
    keyOnMap(false);
    screenOf(375, 812);
    const closer = plainMap(-200, 200);
    mount(<Page map={closer.map} />);
    await press('Switch the land map');
    await settled();
    expect(closer.fit).not.toHaveBeenCalled();
  });

  it('waits for a map that is on its way', async () => {
    const { map, fit, start, end } = plainMap(30, 200);
    mount(<Page map={map} />);
    start();
    await press('Switch the land map');
    await settled();
    expect(fit).not.toHaveBeenCalled();
    end();
    await settled();
    expect(fit).toHaveBeenCalledTimes(1);
  });
});

describe('the card of a thing tapped on the map', () => {
  const nothing = { tool: null as MapTool | null, land: null as string | null, drawing: false, gone: false };
  type State = typeof nothing;

  /** A tapped thing's card with this around it; `then` changes it. How often it was closed by itself. */
  async function card(around: Partial<State>, then: Partial<State>) {
    const close = vi.fn();
    let change: (next: Partial<State>) => void = () => undefined;
    function Card() {
      const [state, setState] = useState<State>({ ...nothing, ...around });
      change = (next) => setState((was) => ({ ...was, ...next }));
      useCardGivesWay(close, state);
      return null;
    }
    mount(<Card />);
    await settled();
    close.mockClear(); // it is opened now
    change(then);
    await settled();
    return close.mock.calls.length;
  }

  it('gives way to a piece of land picked, to a line being drawn, and goes with its layer', async () => {
    expect(await card({}, { land: 'Plot 10' })).toBe(1);
    expect(await card({}, { drawing: true })).toBe(1);
    expect(await card({}, { gone: true })).toBe(1);
    // tapped while a plot's card is open beside the map: both are read
    expect(await card({ land: 'Plot 10', tool: 'fields' }, { tool: null })).toBe(0);
  });

  it('gives way on a phone to a tool whose sheet lies over it, but not to the question about it', async () => {
    expect(await card({}, { tool: 'fields' })).toBe(0); // a wide screen shows both
    screenOf(375, 812);
    expect(await card({}, { tool: 'fields' })).toBe(1);
    expect(await card({}, { tool: 'sage' })).toBe(0);
  });
});
