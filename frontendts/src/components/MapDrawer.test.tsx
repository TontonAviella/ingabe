import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MapDrawer, MapDrawerProvider, ToolSlot, useCardPlace, useMapAboveSheet, useMapDrawer } from '@/components/MapDrawer';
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

function Screen({ map }: { map: MLMap }) {
  const drawer = useMapDrawer();
  const [card, setCard] = useState(false); // of a thing tapped on the map
  useMapAboveSheet({ current: map }, drawer.active !== null || card);
  return (
    <MemoryRouter>
      <MapDrawerProvider drawer={drawer}>
        <MapDrawer drawer={drawer} />
        <ToolSlot tool="fields">
          <Tool />
        </ToolSlot>
        <button
          type="button"
          onClick={() => {
            setCard(!card);
            drawer.close(); // as a tap on the map does on a phone
          }}
        >
          Thing
        </button>
      </MapDrawerProvider>
    </MemoryRouter>
  );
}

const fakeMap = () => ({ panBy: vi.fn(), isMoving: vi.fn(() => false) });
const show = (map: ReturnType<typeof fakeMap>) => mount(<Screen map={map as unknown as MLMap} />);
const press = async (name: string) => click(await findButton(name));
const moves = (map: ReturnType<typeof fakeMap>) => map.panBy.mock.calls.map(([by]) => by as [number, number]);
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
    await press('Fields');
    await vi.waitFor(() => expect(moves(map)).toEqual([[0, 183]]));
    await press('Layers'); // another tool in the same sheet
    await press('Close the drawer');
    await vi.waitFor(() =>
      expect(moves(map)).toEqual([
        [0, 183],
        [0, -183],
      ]),
    );
  });

  it('stays where it is when the card of a tapped thing takes the place of the sheet', async () => {
    const map = fakeMap();
    show(map);
    await press('Fields');
    await vi.waitFor(() => expect(moves(map)).toEqual([[0, 183]]));
    await press('Thing');
    await vi.waitFor(() => expect(document.querySelector('[data-tab=fields]')?.getAttribute('aria-pressed')).toBe('false'));
    expect(moves(map)).toEqual([[0, 183]]);
    await press('Thing'); // its card is closed
    await vi.waitFor(() => expect(moves(map)[1]).toEqual([0, -183]));
  });

  it('is left alone on its way to something, and beside the drawer of a wide screen', async () => {
    const map = fakeMap();
    map.isMoving.mockReturnValue(true);
    show(map);
    await press('Fields');
    await vi.waitFor(() => expect(map.isMoving).toHaveBeenCalled());
    expect(moves(map)).toEqual([]);
    unmountAll();
    localStorage.setItem('ingabe.oneDrawer.tool', 'none');
    screenOf(1280, 800);
    const other = fakeMap();
    show(other);
    await press('Fields');
    await vi.waitFor(() => expect(document.querySelector('[data-tab=fields]')?.getAttribute('aria-pressed')).toBe('true'));
    expect([other.isMoving.mock.calls.length, moves(other)]).toEqual([0, []]);
  });
});
