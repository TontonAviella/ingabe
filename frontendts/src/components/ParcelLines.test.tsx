import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { toast } from 'sonner';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { drawerPadding, OURS } from '@/components/MapDrawer';
import { ParcelLines, parcelAt } from '@/components/ParcelLines';
import type { OpenParcel, ParcelsInView } from '@/hooks/useParcels';
import { byButton, byText, click, mount, unmountAll } from '@/test/dom';
import { parcel } from '@/test/parcels';

afterEach(unmountAll);

const view = (...parcels: OpenParcel[]): ParcelsInView => ({ there: true, close: true, parcels, reading: false, away: false, cut: false });

/** Where the reader stands before anything is tapped. */
const WHERE = { center: { lng: 30, lat: -2 }, zoom: 18 };

function fakeMap() {
  const moves: object[] = [];
  const size = { clientWidth: 375, clientHeight: 812 };
  const layers: string[] = ['field-taps-fill'];
  const sources = new Map<string, { data: GeoJSON.FeatureCollection; setData: (next: GeoJSON.FeatureCollection) => void }>();
  const listeners = new Map<string, Set<(e?: unknown) => void>>();
  const listen = (name: string) => listeners.get(name) ?? (listeners.set(name, new Set()).get(name) as Set<(e?: unknown) => void>);
  const heard = { get: (name: string) => (e?: unknown) => [...listen(name)].forEach((fn) => fn(e)) };
  const visibility: Record<string, string> = {};
  /** What lies under a tap, by the layer that is asked. */
  const there: Record<string, object[]> = {};
  const map = {
    style: {},
    isStyleLoaded: () => true,
    getLayer: (id: string) => layers.includes(id),
    addLayer: ({ id }: { id: string }, before?: string) => layers.splice(before ? layers.indexOf(before) : layers.length, 0, id),
    removeLayer: (id: string) => layers.splice(layers.indexOf(id), 1),
    getSource: (id: string) => sources.get(id),
    addSource: (id: string, { data }: { data: GeoJSON.FeatureCollection }) => {
      const source = {
        data,
        setData: (next: GeoJSON.FeatureCollection) => {
          source.data = next;
        },
      };
      sources.set(id, source);
    },
    removeSource: (id: string) => sources.delete(id),
    moveLayer: () => undefined,
    getCenter: () => WHERE.center,
    getZoom: () => WHERE.zoom,
    getBearing: () => 0,
    getPitch: () => 0,
    isMoving: () => false,
    getContainer: () => size,
    project: () => ({ x: 187, y: 400 }),
    unproject: ([, y]: [number, number]) => ({ lng: 30, lat: -y }),
    cameraForBounds: (_box: unknown, { padding }: { padding: { bottom: number } }) => ({ zoom: 19, room: padding.bottom }),
    easeTo: (to: object) => moves.push(to),
    setLayoutProperty: (id: string, _: string, value: string) => {
      visibility[id] = value;
    },
    queryRenderedFeatures: (_at: unknown, asked?: { layers: string[] }) => asked?.layers.flatMap((id) => there[id] ?? []) ?? [],
    on: (name: string, fn: () => void) => listen(name).add(fn),
    off: (name: string, fn: () => void) => listen(name).delete(fn),
  } as unknown as MLMap;
  const tap = (on: Record<string, object[]>) => {
    for (const id of Object.keys(there)) delete there[id];
    Object.assign(there, on);
    heard.get('click')?.({ point: { x: 1, y: 1 } });
  };
  const drawn = (id: string) => sources.get(id)?.data.features ?? [];
  return { map, layers, sources, heard, tap, drawn, visibility, moves, size };
}

function Lines({
  map,
  seen = view(parcel('1')),
  ...props
}: {
  map: MLMap;
  seen?: ParcelsInView;
  on?: boolean;
  inFields?: boolean;
  numbered?: boolean;
  sheet?: boolean;
}) {
  const [more, setMore] = useState(false);
  const [open, setOpen] = useState<OpenParcel | null>(null);
  return (
    <ParcelLines
      map={map}
      seen={seen}
      on
      open={open}
      onOpen={setOpen}
      drawing={false}
      inFields={false}
      card={false}
      sheet={false}
      lit
      numbered
      more={more}
      onMore={setMore}
      onZoom={() => undefined}
      {...props}
    />
  );
}
const DRAWN = [
  'parcels-hit',
  'parcels-farm',
  'parcels-edge',
  'parcels-line',
  'parcels-open-edge',
  'parcels-open-line',
  'parcels-number',
  'field-taps-fill',
];
/** While one is open the land around it is dark, and its own line is not. */
const DARK_AROUND = DRAWN.flatMap((id) => (id === 'parcels-open-edge' ? ['parcels-open-edge-spotlight', id] : [id]));
const here = { 'parcels-hit': [{ properties: { upi: '9/01/01/01/1' } }] };

it('draws the parcels under the fields, again after a new background, and takes them off when switched off', async () => {
  const m = fakeMap();
  mount(<Lines map={m.map} on={false} />);
  expect(m.layers).toEqual(['field-taps-fill']);
  unmountAll();
  mount(<Lines map={m.map} />);
  await vi.waitFor(() => expect(m.layers).toEqual(DRAWN));
  m.layers.splice(0, DRAWN.length - 1); // a new background: everything of ours is off the map
  m.sources.clear();
  m.heard.get('style.load')?.();
  expect(m.layers).toEqual(DRAWN);
  m.tap(here);
  await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(1));
  await vi.waitFor(() => expect(m.layers).toEqual(DARK_AROUND));
  m.layers.splice(0, DARK_AROUND.length - 1);
  m.sources.clear();
  m.heard.get('style.load')?.();
  expect(m.drawn('parcel-open')).toHaveLength(1); // the one that is open is still the one that is lit
  expect(m.layers).toEqual(DARK_AROUND);
  unmountAll();
  expect([...m.sources.keys()]).toEqual(['parcels-open-edge-spotlight']);
  expect(m.drawn('parcels-open-edge-spotlight')).toEqual([]); // and the land is light again
});

it('writes a parcel’s short number and its size on it, and tells farm land from other land', async () => {
  const m = fakeMap();
  mount(<Lines map={m.map} seen={view(parcel('1'), parcel('2', { farm: false, size: null }), parcel('3', { farm: null }))} />);
  await vi.waitFor(() => expect(m.drawn('parcel-numbers')).toHaveLength(3));
  expect(m.drawn('parcel-numbers').map((f) => f.properties)).toEqual([
    { number: '1', size: '\n0.27 ha', farm: true },
    { number: '2', size: '', farm: false },
    { number: '3', size: '\n0.27 ha', farm: false },
  ]);
  expect(m.drawn('parcels').map((f) => f.properties?.farm)).toEqual([true, false, false]);
});

it('goes on while the map has lost its graphics, as a phone’s does', async () => {
  const m = fakeMap();
  const seen = view(parcel('1'));
  let change: (more: { numbered: boolean }) => void = () => undefined;
  function Page() {
    const [more, setMore] = useState({ numbered: false });
    change = setMore;
    return (
      <>
        <p>{more.numbered ? 'Fields is open' : 'The map'}</p>
        <Lines map={m.map} seen={seen} {...more} />
      </>
    );
  }
  mount(<Page />);
  await vi.waitFor(() => expect(m.layers).toEqual(DRAWN));
  const broken = () => {
    throw new TypeError("Cannot read properties of null (reading 'getLayer')");
  };
  const { getLayer, getSource, style } = m.map;
  m.tap(here);
  await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(1));
  Object.assign(m.map, { style: null, getLayer: broken, getSource: broken });
  change({ numbered: true });
  await vi.waitFor(() => expect(byText('Fields is open')).not.toBeNull());
  Object.assign(m.map, { style, getLayer, getSource });
  m.sources.get('parcel-open')?.setData({ type: 'FeatureCollection', features: [] }); // the map puts back what it had before
  m.heard.get('style.load')?.();
  m.heard.get('styledata')?.();
  expect(m.visibility['parcels-number']).toBe('visible');
  expect(m.drawn('parcel-open')).toHaveLength(1);
});

it('leaves the numbers off the map where only the lines are wanted', async () => {
  const m = fakeMap();
  mount(<Lines map={m.map} numbered={false} />);
  await vi.waitFor(() => expect(m.visibility['parcels-number']).toBe('none'));
  unmountAll();
  mount(<Lines map={m.map} />);
  await vi.waitFor(() => expect(m.visibility['parcels-number']).toBe('visible'));
});

it('opens a card for the parcel that is tapped: its size first, its number to copy, where it lies and how exact its lines are', async () => {
  const m = fakeMap();
  const writeText = vi.fn(async () => undefined);
  vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
  const [told, refused] = [vi.spyOn(toast, 'success'), vi.spyOn(toast, 'error')];
  mount(<Lines map={m.map} />);
  await vi.waitFor(() => expect(m.layers).toEqual(DRAWN));
  m.tap(here);
  await vi.waitFor(() => expect(byText('0.27 ha')).not.toBeNull());
  for (const said of ['registered', '2,725 m²', 'Made up', 'A cell', 'A sector', 'A district', 'Agriculture zone'])
    expect(byText(said)).not.toBeNull();
  expect(byText('The parcel map, read 28 Dec 2026. Its lines can be about 2 m off on a drone photo.')).not.toBeNull();
  await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(1));
  click(document.querySelector('[aria-label="Copy parcel number 9/01/01/01/1"]') as HTMLButtonElement);
  await vi.waitFor(() => expect(told).toHaveBeenCalledWith('Parcel number copied'));
  expect(writeText).toHaveBeenCalledWith('9/01/01/01/1');
  // a browser that refuses says so: nothing happened at all until 2027-01-01
  writeText.mockRejectedValueOnce(new DOMException('no', 'NotAllowedError'));
  click(document.querySelector('[aria-label="Copy parcel number 9/01/01/01/1"]') as HTMLButtonElement);
  await vi.waitFor(() => expect(refused).toHaveBeenCalledWith('Could not copy here: select the text and copy it'));
  vi.unstubAllGlobals();
  click(document.querySelector('[aria-label="Close"]') as HTMLButtonElement);
  await vi.waitFor(() => expect(document.querySelector('section')).toBeNull());
  await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(0));
});

it('knows the parcel under a tap that is about something else, as a square of the satellite’s map', () => {
  const { map, layers, tap } = fakeMap();
  const parcels = [parcel('1'), parcel('2')];
  const point = { x: 1, y: 1 } as Parameters<typeof parcelAt>[1];
  tap(here);
  expect(parcelAt(map, point, parcels)).toBeNull(); // the parcels are not drawn
  layers.push('parcels-hit');
  expect(parcelAt(map, point, parcels)).toBe(parcels[0]);
  expect(parcelAt(map, point, [parcels[1]])).toBeNull(); // no longer in view
  tap({});
  expect(parcelAt(map, point, parcels)).toBeNull(); // a road
});

it('leaves the card to Fields while that is open, and a tap on a field to the field’s own card', async () => {
  const m = fakeMap();
  mount(<Lines map={m.map} inFields />);
  await vi.waitFor(() => expect(m.layers).toEqual(DRAWN));
  m.tap(here);
  await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(1));
  expect(document.querySelector('section')).toBeNull();
  m.tap({ ...here, 'field-taps-fill': [{ properties: { id: 'f1' } }] });
  await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(0));
});

it('says that the land register is being read, or is not answering, only where parcels would be', async () => {
  const m = fakeMap();
  const says = () => document.querySelector('[role="status"]')?.textContent ?? null;
  mount(<Lines map={m.map} seen={{ ...view(), reading: true }} />);
  await vi.waitFor(() => expect(says()).toBe('Reading the land register…'));
  unmountAll();
  mount(<Lines map={m.map} seen={{ ...view(), away: true }} />);
  await vi.waitFor(() => expect(says()).toBe('The land register is not answering just now'));
  unmountAll();
  mount(<Lines map={m.map} seen={{ ...view(), away: true, close: false }} />);
  expect(says()).toBeNull();
});

// Roger, 2026-12-28: "Users claim that they don't see well those parcels because phones is too small"
describe('on a phone', () => {
  const wide = window.innerWidth;
  beforeEach(() => {
    window.innerWidth = 375;
  });
  afterEach(() => {
    unmountAll(); // while it is still a phone
    drawerPadding(false);
    window.innerWidth = wide;
  });
  const near = parcel('1');
  near.parcel.geometry = {
    type: 'Polygon',
    coordinates: [
      [
        [30, -2],
        [30.001, -2],
        [30.001, -2.001],
        [30, -2],
      ],
    ],
  }; // prettier-ignore
  const opened = async (props = {}) => {
    const m = fakeMap();
    mount(<Lines map={m.map} seen={view(near)} {...props} />);
    await vi.waitFor(() => expect(m.layers).toEqual(DRAWN));
    m.tap(here);
    await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(1));
    return m;
  };
  const closed = async () => {
    click(byButton('Close') as HTMLButtonElement);
    await vi.waitFor(() => expect(document.querySelector('section')).toBeNull());
  };

  it('goes to the parcel that is tapped and says what it is in one strip, the rest when it is asked for', async () => {
    const m = await opened();
    await vi.waitFor(() => expect(m.moves).toHaveLength(1));
    expect([byText('Parcel 1'), byText('0.27 ha'), byText('Made up village, A cell')]).not.toContain(null);
    expect(byText('A district')).toBeNull();
    click(byButton(/More about it$/) as HTMLButtonElement);
    await vi.waitFor(() => expect(byText('A district')).not.toBeNull());
    expect([byText('Registered size'), byText('2,725 m²')]).not.toContain(null);
    expect(byText('registered')).toBeNull(); // its size stands over it already
    await vi.waitFor(() => expect(m.moves).toHaveLength(2));
    const [strip, whole] = m.moves as { room: number }[];
    expect(whole.room).toBeGreaterThan(strip.room); // a taller card leaves it less room
    click(byButton('Zoom to it') as HTMLButtonElement);
    expect(m.moves).toHaveLength(3);
  });

  it('leads back to where the reader was when it is closed', async () => {
    const m = await opened();
    await vi.waitFor(() => expect(m.moves).toHaveLength(1));
    m.heard.get('movestart')(OURS); // the map's own way there
    await closed();
    expect(m.moves[1]).toMatchObject(WHERE);
  });

  it('leaves them where they are when they moved the map themselves', async () => {
    const m = await opened();
    await vi.waitFor(() => expect(m.moves).toHaveLength(1));
    m.heard.get('movestart')({}); // a finger, the button for the whole farm, or Sage who showed another place
    await closed();
    expect(m.moves).toHaveLength(1);
  });

  it('leads back as well when land without a parcel is tapped, and not when another thing is', async () => {
    const m = await opened();
    await vi.waitFor(() => expect(m.moves).toHaveLength(1));
    m.tap({});
    await vi.waitFor(() => expect(document.querySelector('section')).toBeNull());
    expect(m.moves[1]).toMatchObject(WHERE);
    m.tap(here);
    await vi.waitFor(() => expect(m.moves).toHaveLength(3));
    m.tap({ 'field-taps-fill': [{ properties: { id: 'f1' } }] });
    await vi.waitFor(() => expect(document.querySelector('section')).toBeNull());
    expect(m.moves).toHaveLength(3);
  });

  it('leads back to the map as it stands with nothing over it, when the first tap was above a sheet', async () => {
    const room = drawerPadding(true); // the sheet that gives way to the parcel's strip
    const up = ((room?.bottom ?? 0) - 130) / 2;
    const m = await opened();
    await vi.waitFor(() => expect(m.moves).toHaveLength(1));
    await closed();
    expect(m.moves[1]).toMatchObject({ zoom: 18, center: { lng: 30, lat: up - 400 } });
  });

  it('is not brought back to the parcel by a sheet that closes, and is once the phone is turned', async () => {
    const m = fakeMap();
    let cover: (sheet: boolean) => void = () => undefined;
    function Page() {
      const [sheet, setSheet] = useState(false);
      cover = setSheet;
      return (
        <>
          <p>{sheet ? 'Sage is open' : 'The map'}</p>
          <Lines map={m.map} seen={view(near)} sheet={sheet} />
        </>
      );
    }
    mount(<Page />);
    await vi.waitFor(() => expect(m.layers).toEqual(DRAWN));
    m.tap(here);
    await vi.waitFor(() => expect(m.moves).toHaveLength(1));
    for (const [sheet, says] of [
      [true, 'Sage is open'],
      [false, 'The map'],
    ] as const) {
      cover(sheet);
      await vi.waitFor(() => expect(byText(says)).not.toBeNull());
    }
    m.heard.get('resize')({}); // the browser's own bar came or went
    expect(m.moves).toHaveLength(1);
    const high = window.innerHeight;
    Object.assign(m.size, { clientWidth: 740, clientHeight: 360 });
    Object.assign(window, { innerWidth: 740, innerHeight: 360 });
    m.heard.get('movestart')({}); // a map that changes its size says that it moves
    m.heard.get('resize')({});
    window.innerHeight = high;
    expect(m.moves).toHaveLength(2);
    await closed();
    expect(m.moves[2]).toMatchObject(WHERE); // still the way back
  });

  it('stands still under a sheet, which has its own room', async () => {
    const m = await opened({ sheet: true });
    await vi.waitFor(() => expect(document.querySelector('section')).not.toBeNull());
    expect(m.moves).toEqual([]);
  });
});

it('leaves a computer’s map where it is: the card stands beside the parcel there', async () => {
  const m = fakeMap();
  mount(<Lines map={m.map} />);
  await vi.waitFor(() => expect(m.layers).toEqual(DRAWN));
  m.tap(here);
  await vi.waitFor(() => expect(byText('Registered parcel')).not.toBeNull());
  expect(m.moves).toEqual([]);
});
