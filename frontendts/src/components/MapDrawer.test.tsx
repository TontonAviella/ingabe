import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  drawerPadding,
  MapDrawer,
  MapDrawerProvider,
  type Tool as MapTool,
  ToolSlot,
  useCardGivesWay,
  useCardPlace,
  useMapAboveSheet,
  useMapDrawer,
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

/** A map that knows how far it has gone up, and is on its way there until it has arrived. */
function fakeMap() {
  let then: (() => void)[] = [];
  const map = {
    up: 0,
    moving: false,
    isMoving: () => map.moving,
    panBy: ([, by]: [number, number]) => {
      map.up += by;
      map.moving = true;
    },
    project: ([, place]: [number, number]) => ({ x: 0, y: place - map.up }),
    once: (_: string, next: () => void) => then.push(next),
    off: (_: string, next: () => void) => {
      then = then.filter((t) => t !== next);
    },
    arrive: () => {
      while (map.moving) {
        map.moving = false;
        const due = then;
        then = [];
        for (const next of due) next();
      }
    },
  };
  return map;
}
const show = (map: ReturnType<typeof fakeMap>) => mount(<Screen map={map as unknown as MLMap} />);
const press = async (name: string) => click(await findButton(name));
const settled = () => new Promise((resolve) => setTimeout(resolve, 0)); // React has done what the press asked for
/** Presses these one after another, each once the map has arrived; how far up it stands in the end. */
const after = async (map: ReturnType<typeof fakeMap>, ...names: string[]) => {
  for (const name of names) {
    await press(name);
    await settled();
    map.arrive();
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
    await settled();
    map.arrive();
    expect(Math.round(map.up)).toBe(183);
    for (const name of ['Close the drawer', 'Fields', 'Close the drawer']) await press(name);
    await settled();
    map.arrive();
    expect(Math.round(map.up)).toBe(0);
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
    map.arrive();
    map.up = 0;
    expect(drawerPadding()?.bottom).toBe(496); // the farm is shown in what the sheet leaves free
    expect(await after(map, 'Close the drawer')).toBe(-183);
  });

  it('is left alone beside the drawer of a wide screen', async () => {
    screenOf(1280, 800);
    const map = fakeMap();
    show(map);
    expect(await after(map, 'Fields', 'Close the drawer', 'Low thing')).toBe(0);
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
