import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { AdminLevelsOverlay } from '@/components/AdminLevelsOverlay';
import { byButton, byText, click, mount, unmountAll } from '@/test/dom';

vi.mock('@/hooks/useRwandaApi', () => ({
  useDistrictNdviMap: () => ({ data: { type: 'FeatureCollection', features: [], vegetation: false } }),
  useAdminOutlines: () => ({ data: { type: 'FeatureCollection', features: [], level: 'village' } }),
}));

afterEach(unmountAll);

function fakeMap() {
  const heard = new Map<string, (e: unknown) => void>();
  const lit: unknown[] = [];
  const layers = new Set<string>();
  const sources = new Map<string, object>();
  const map = {
    style: {},
    getZoom: () => 18,
    getBounds: () => ({ getWest: () => 30, getSouth: () => -2, getEast: () => 30.1, getNorth: () => -1.9 }),
    getSource: (id: string) => sources.get(id),
    addSource: (id: string) => sources.set(id, { setData: () => undefined }),
    getLayer: (id: string) => layers.has(id),
    addLayer: ({ id }: { id: string }) => layers.add(id),
    setLayoutProperty: () => undefined,
    setFilter: (_: string, filter: unknown[]) => lit.push(filter[2]),
    queryRenderedFeatures: (_: unknown, { layers: [id] }: { layers: string[] }) => [
      id === 'rw-admin-unit-hit'
        ? { properties: { id: 'v1', level: 'village', name: 'Made up', cell: 'A cell', sector: 'A sector' } }
        : { properties: { district: 'Some' } },
    ],
    on: (name: string, fn: (e: unknown) => void) => heard.set(name, fn),
    once: () => undefined,
    off: (name: string) => heard.delete(name),
    getCanvas: () => document.createElement('canvas'),
  } as unknown as MLMap;
  return { map, lit, point: () => heard.get('mousemove')?.({ point: { x: 50, y: 60 }, lngLat: { lng: 30, lat: -2 } }) };
}

function Page({ map }: { map: MLMap }) {
  const [card, setCard] = useState(false);
  return (
    <>
      <button type="button" onClick={() => setCard(!card)}>
        Open or close a card
      </button>
      <AdminLevelsOverlay map={map} lines quiet={card} onPlace={() => undefined} />
    </>
  );
}

// Roger, 2026-12-28: on a phone, where a tap is also taken for a pointer, the village's box lay over the parcel's card
it('takes the box of the place under the pointer, and its lit border, away for a card, and does not bring them back after it', async () => {
  const m = fakeMap();
  mount(<Page map={m.map} />);
  const box = () => byText('Made up village');
  await vi.waitFor(() => {
    m.point();
    expect(box()).not.toBeNull();
  });
  expect(m.lit.at(-1)).toBe('v1');
  const button = byButton('Open or close a card') as HTMLButtonElement;
  click(button);
  await vi.waitFor(() => expect(box()).toBeNull());
  expect(m.lit.at(-1)).toBe('');
  click(button);
  await new Promise((settled) => setTimeout(settled, 30));
  expect(box()).toBeNull();
});
