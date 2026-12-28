import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { ParcelLines } from '@/components/ParcelLines';
import type { OpenParcel, ParcelsInView } from '@/hooks/useParcels';
import { byText, click, mount, unmountAll } from '@/test/dom';
import { parcel } from '@/test/parcels';

afterEach(unmountAll);

const view = (...parcels: OpenParcel[]): ParcelsInView => ({ there: true, close: true, parcels, reading: false, away: false, cut: false });

function fakeMap() {
  const layers: string[] = ['field-taps-fill'];
  const sources = new Map<string, { data: GeoJSON.FeatureCollection; setData: (next: GeoJSON.FeatureCollection) => void }>();
  const heard = new Map<string, (e?: unknown) => void>();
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
    setLayoutProperty: (id: string, _: string, value: string) => {
      visibility[id] = value;
    },
    getZoom: () => 18,
    queryRenderedFeatures: (_at: unknown, asked?: { layers: string[] }) => asked?.layers.flatMap((id) => there[id] ?? []) ?? [],
    on: (name: string, fn: () => void) => heard.set(name, fn),
    off: (name: string) => heard.delete(name),
  } as unknown as MLMap;
  const tap = (on: Record<string, object[]>) => {
    for (const id of Object.keys(there)) delete there[id];
    Object.assign(there, on);
    heard.get('click')?.({ point: { x: 1, y: 1 } });
  };
  const drawn = (id: string) => sources.get(id)?.data.features ?? [];
  return { map, layers, sources, heard, tap, drawn, visibility };
}

function Lines({
  map,
  seen = view(parcel('1')),
  ...more
}: {
  map: MLMap;
  seen?: ParcelsInView;
  on?: boolean;
  inFields?: boolean;
  numbered?: boolean;
}) {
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
      numbered
      onZoom={() => undefined}
      {...more}
    />
  );
}
const DRAWN = [
  'parcels-hit',
  'parcels-farm',
  'parcels-edge',
  'parcels-line',
  'parcels-open-fill',
  'parcels-open-edge',
  'parcels-open-line',
  'parcels-number',
  'field-taps-fill',
];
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
  m.layers.splice(0, DRAWN.length - 1);
  m.sources.clear();
  m.heard.get('style.load')?.();
  expect(m.drawn('parcel-open')).toHaveLength(1); // the one that is open is still the one that is lit
  unmountAll();
  expect(m.layers).toEqual(['field-taps-fill']);
  expect(m.sources.size).toBe(0);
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
  mount(<Lines map={m.map} />);
  await vi.waitFor(() => expect(m.layers).toEqual(DRAWN));
  m.tap(here);
  await vi.waitFor(() => expect(byText('0.27 ha')).not.toBeNull());
  for (const said of ['registered', '2,725 m²', 'Made up', 'A cell', 'A sector', 'A district', 'Agriculture zone'])
    expect(byText(said)).not.toBeNull();
  expect(byText('The parcel map, read 28 Dec 2026. Its lines can be about 2 m off on a drone photo.')).not.toBeNull();
  await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(1));
  click(document.querySelector('[aria-label="Copy parcel number 9/01/01/01/1"]') as HTMLButtonElement);
  await vi.waitFor(() => expect(byText('Copied')).not.toBeNull());
  expect(writeText).toHaveBeenCalledWith('9/01/01/01/1');
  vi.unstubAllGlobals();
  click(document.querySelector('[aria-label="Close"]') as HTMLButtonElement);
  await vi.waitFor(() => expect(document.querySelector('section')).toBeNull());
  await vi.waitFor(() => expect(m.drawn('parcel-open')).toHaveLength(0));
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
