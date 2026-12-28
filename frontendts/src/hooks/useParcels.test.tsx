import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { type ParcelsInView, useParcelsInView } from '@/hooks/useParcels';
import { mount, unmountAll } from '@/test/dom';
import { parcel } from '@/test/parcels';

const DEGREES = 100; // squares of a degree
let answer: (url: string) => Promise<Response>;
let asked: string[];
let seen: ParcelsInView;

const about = () => Response.json({ squares_a_degree: DEGREES });
const square = () =>
  Response.json({ type: 'FeatureCollection', features: [parcel('1').parcel], read_on: '2026-12-28', source: 'The parcel map', lines_m: 2 });
const isAbout = (url: string) => url.endsWith('/parcels');
const squaresAsked = () => asked.filter((url) => !isAbout(url)).length;

/** A map that shows `across` squares each way. */
function fakeMap(across: number): MLMap {
  const [west, south, wide] = [30.001, -2.049, (across - 0.5) / DEGREES];
  return {
    getBounds: () => ({ getWest: () => west, getEast: () => west + wide, getSouth: () => south, getNorth: () => south + wide }),
    getCenter: () => ({ lng: west + wide / 2, lat: south + wide / 2 }),
    getZoom: () => 17,
    on: vi.fn(),
    off: vi.fn(),
  } as unknown as MLMap;
}

let change: (farm: boolean) => void = () => undefined;
function View({ map }: { map: MLMap }) {
  const [farm, setFarm] = useState(true);
  change = setFarm;
  seen = useParcelsInView(map, farm, true);
  return null;
}

beforeEach(() => {
  asked = [];
  seen = { there: false, close: false, parcels: [], reading: false, away: false, cut: false };
  vi.stubGlobal('fetch', (url: string) => {
    asked.push(url);
    return answer(url);
  });
});
afterEach(() => {
  unmountAll();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

// the clock React plans its own work by stays as it is
const fakeTime = () => vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date'] });
/** Lets `seconds` go by, with what is asked and answered in them. */
async function pass(seconds: number) {
  for (let s = 0; s < seconds; s++) {
    await vi.advanceTimersByTimeAsync(1000);
    await new Promise((done) => setImmediate(done)); // React draws
  }
}

it.each([
  ['there is no connection', () => Promise.reject(new TypeError('Failed to fetch'))],
  ['nobody answers behind the gateway', async () => new Response('<html>', { status: 502 })],
])('comes back by itself after %s', async (_, away) => {
  fakeTime();
  answer = away;
  mount(<View map={fakeMap(1)} />);
  await pass(120);
  expect(seen.there).toBe(false);
  answer = async (url) => (isAbout(url) ? about() : square());
  await pass(20);
  expect([seen.there, seen.parcels.length, seen.away]).toEqual([true, 1, false]);
});

it('asks a land register that is away again, now and then, until it answers', async () => {
  fakeTime();
  answer = async (url) => (isAbout(url) ? about() : Response.json({ detail: 'It is not answering.' }, { status: 503 }));
  mount(<View map={fakeMap(1)} />);
  await pass(30);
  expect([seen.away, seen.parcels.length]).toEqual([true, 0]);
  await pass(270);
  expect(squaresAsked()).toBeLessThan(25);
  answer = async (url) => (isAbout(url) ? about() : square());
  await pass(75);
  expect([seen.away, seen.parcels.length]).toEqual([false, 1]);
  const all = asked.length;
  await pass(300);
  expect(asked.length).toBe(all);
});

it('asks once where the server has no parcels', async () => {
  fakeTime();
  answer = async () => Response.json({ detail: 'Not Found' }, { status: 404 });
  mount(<View map={fakeMap(1)} />);
  await pass(300);
  expect(asked).toHaveLength(1);
  expect(seen.there).toBe(false);
});

it('says that a wide view is not all there', async () => {
  answer = async (url) => (isAbout(url) ? about() : square());
  mount(<View map={fakeMap(3)} />);
  await vi.waitFor(() => expect([seen.parcels.length, seen.reading, seen.cut]).toEqual([1, false, false]));
  unmountAll();
  asked = [];
  mount(<View map={fakeMap(5)} />);
  await vi.waitFor(() => expect([seen.parcels.length, seen.reading, seen.cut]).toEqual([1, false, true]));
  const squares = asked.filter((url) => !isAbout(url)).map((url) => url.split('/parcels/')[1]);
  expect(squares).toHaveLength(16);
  expect(squares[0]).toBe('3002/-203'); // the land that is looked at is read first
});

it('has no parcels on a map that is not a farm’s, also when the server said that it has them', async () => {
  answer = async (url) => (isAbout(url) ? about() : square());
  mount(<View map={fakeMap(1)} />);
  await vi.waitFor(() => expect(seen.there).toBe(true));
  change(false);
  await vi.waitFor(() => expect(seen.there).toBe(false));
});
