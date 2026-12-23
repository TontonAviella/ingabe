import type { Map as MLMap } from 'maplibre-gl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchNextPictures, picturesIn, pictureZoom } from './nextPictures';

const HERE = window.location.origin; // the app writes full addresses into the map's style
const FARM = {
  type: 'raster' as const,
  tiles: [`${HERE}/api/layer/Lfarm/{z}/{x}/{y}.webp?v=17`],
  tileSize: 256,
  minzoom: 14,
  maxzoom: 22,
  bounds: [29.99, -2.01, 30.01, -1.99] as [number, number, number, number],
};

describe('which pictures a view needs', () => {
  it('asks for the zoom MapLibre asks for', () => {
    expect(pictureZoom(18, 256)).toBe(19);
    expect(pictureZoom(18.6, 256)).toBe(20); // it rounds
    expect(pictureZoom(18)).toBe(18);
  });

  it('names every picture in the box, and none outside the map or its zooms', () => {
    const all = picturesIn(FARM, 16, [0, -80, 60, 80]); // far wider than the farm
    expect(all).toContain(`${HERE}/api/layer/Lfarm/16/38229/33132.webp?v=17`);
    expect(all.length).toBeLessThan(40); // the farm's own, not the world's
    expect(picturesIn(FARM, 23, [0, -80, 60, 80])).toEqual([]);
    expect(picturesIn(FARM, 13, [0, -80, 60, 80])).toEqual([]);
    expect(picturesIn(FARM, 16, [31, -2, 32, -1])).toEqual([]);
  });
});

describe('fetching them while the map rests', () => {
  const asked: string[] = [];
  let does: Record<string, (e?: unknown) => void>;

  /** A map 1024 by 768 pixels over the farm, at zoom 17: its own pictures are of zoom 18. */
  function rest(over: { sources?: object; visibility?: string } = {}) {
    does = {};
    const degrees = 360 / (512 * 2 ** 17); // one pixel's width
    fetchNextPictures({
      on: (name: string, act: () => void) => {
        does[name] = act;
      },
      getZoom: () => 17,
      getContainer: () => ({ clientWidth: 1024, clientHeight: 768 }),
      unproject: ([x, y]: [number, number]) => ({ lng: 30 + (x - 512) * degrees, lat: -2 - (y - 384) * degrees }),
      getStyle: () => ({
        sources: over.sources ?? { farm: FARM },
        layers: [{ id: 'photo', type: 'raster', source: 'farm', layout: { visibility: over.visibility ?? 'visible' } }],
      }),
    } as unknown as MLMap);
    does.idle();
  }
  const zooms = () => [...new Set(asked.map((address) => new URL(address).pathname.split('/')[4]))].sort();

  beforeEach(() => {
    asked.length = 0;
    vi.useFakeTimers();
    vi.stubGlobal('fetch', async (address: string, { signal }: { signal: AbortSignal }) => {
      asked.push(address);
      await new Promise((done) => setTimeout(done, 100));
      signal.throwIfAborted();
      return new Response('picture');
    });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('takes the next step in, then the next step out, each once', async () => {
    rest();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(new URL(asked[0]).pathname.split('/')[4]).toBe('19'); // the sharper ones first
    expect(zooms()).toEqual(['17', '19']);
    const first = asked.length;
    expect(new Set(asked).size).toBe(first);
    does.idle(); // the map rests again at the same place
    await vi.advanceTimersByTimeAsync(10_000);
    expect(asked.length).toBe(first);
  });

  it('looks around the pointer, where a zoom goes', async () => {
    rest();
    does.movestart();
    asked.length = 0;
    does.mousemove({ point: { x: 1024, y: 768 } });
    does.idle();
    await vi.advanceTimersByTimeAsync(10_000);
    const corner = asked.filter((address) => address.includes('/19/')).map((address) => Number(new URL(address).pathname.split('/')[5]));
    expect(Math.min(...corner)).toBeGreaterThanOrEqual(Math.floor(((30 + 180) / 360) * 2 ** 19));
  });

  it('stops when the map moves', async () => {
    rest();
    await vi.advanceTimersByTimeAsync(300);
    expect(asked.length).toBe(4); // four at a time, so the map's own come first
    does.movestart();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(asked.length).toBe(4);
  });

  it('fetches one round at a time, however often the map is painted again', async () => {
    rest();
    for (let i = 0; i < 5; i++) {
      await vi.advanceTimersByTimeAsync(260); // a round of some seconds is on its way
      does.idle();
    }
    expect(new Set(asked).size).toBe(asked.length);
    const underWay = asked.length;
    does.remove(); // the page is left
    await vi.advanceTimersByTimeAsync(10_000);
    expect(asked.length).toBe(underWay);
  });

  it('leaves alone a hidden map and pictures that the browser would not keep', async () => {
    rest({ visibility: 'none' });
    await vi.advanceTimersByTimeAsync(10_000);
    rest({ sources: { farm: { ...FARM, tiles: [`${HERE}/api/layer/Lfarm/{z}/{x}/{y}.webp`] } } });
    await vi.advanceTimersByTimeAsync(10_000);
    rest({ sources: { farm: { ...FARM, tiles: ['https://tiles.example/api/layer/{z}/{x}/{y}.png?v=1'] } } });
    await vi.advanceTimersByTimeAsync(10_000);
    expect(asked).toEqual([]);
  });

  it('spares someone who saves data or has a slow connection', async () => {
    for (const connection of [{ saveData: true }, { effectiveType: '2g' }, { effectiveType: 'slow-2g' }]) {
      vi.stubGlobal('navigator', { connection });
      rest();
      await vi.advanceTimersByTimeAsync(10_000);
    }
    expect(asked).toEqual([]);
  });

  it('works on the connection it is for: long trips, which the browser calls 3g', async () => {
    vi.stubGlobal('navigator', { connection: { effectiveType: '3g', saveData: false } });
    rest();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(asked.length).toBeGreaterThan(0);
  });

  it('gives up quietly when a picture does not come', async () => {
    vi.stubGlobal('fetch', async (address: string) => {
      asked.push(address);
      return new Response('', { status: 500 });
    });
    rest();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(asked.length).toBe(4);
  });
});
