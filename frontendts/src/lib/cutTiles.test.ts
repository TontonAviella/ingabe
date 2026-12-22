import type { Map as MLMap } from 'maplibre-gl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { askAgainForCutTiles, type MapErrorEvent } from './cutTiles';

const CUT = { name: 'InvalidStateError', message: 'The source image could not be decoded.' };
const fetchMock = vi.fn();

/** A map with one photo layer and one tile of it in view that could not be opened. */
function aMap() {
  const tile = { tileID: { key: '21-1-2', canonical: { url: (urls: string[]) => urls[0].replace('{z}/{x}/{y}', '21/1/2') } } };
  const tiles = { getTileByID: vi.fn((): unknown => tile), _reloadTile: vi.fn(async () => undefined) };
  const sources: Record<string, object> = {
    photo: { id: 'photo', type: 'raster', tiles: ['/api/layer/L1/{z}/{x}/{y}.webp?v=1'], scheme: 'xyz' },
    lines: { id: 'lines', type: 'vector', tiles: ['/api/layer/L2/{z}/{x}/{y}.mvt'] },
  };
  const map = { getSource: (id: string) => sources[id], getPixelRatio: () => 1, style: { tileManagers: { photo: tiles } } };
  const event = (error: object, sourceId = 'photo') => ({ error, sourceId, tile }) as unknown as MapErrorEvent;
  return { map: map as unknown as MLMap, tiles, event };
}

describe('askAgainForCutTiles', () => {
  beforeEach(() => {
    fetchMock.mockReset().mockImplementation(async () => new Response('whole'));
    vi.stubGlobal('fetch', fetchMock);
  });
  afterEach(() => vi.unstubAllGlobals());

  it('asks the server for the tile again, past the copy the browser keeps, and then loads it hidden', async () => {
    const { map, tiles, event } = aMap();
    expect(askAgainForCutTiles(map)(event(CUT))).toBe(true);
    await vi.waitFor(() => expect(tiles._reloadTile).toHaveBeenCalledWith('21-1-2', 'loading'));
    expect(fetchMock.mock.calls).toEqual([['/api/layer/L1/21/1/2.webp?v=1', { cache: 'reload' }]]);
  });

  it('asks once: a new copy that is no better is an error like any other', () => {
    const { map, event } = aMap();
    const askedAgain = askAgainForCutTiles(map);
    expect([askedAgain(event(CUT)), askedAgain(event(CUT))]).toEqual([true, false]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('lets the map ask, and say what is wrong, when there is no answer the second time', async () => {
    fetchMock.mockRejectedValue(new TypeError('Failed to fetch'));
    const { map, tiles, event } = aMap();
    askAgainForCutTiles(map)(event(CUT));
    await vi.waitFor(() => expect(tiles._reloadTile).toHaveBeenCalledTimes(1));
  });

  it('leaves a tile alone that the map no longer shows', async () => {
    const { map, tiles, event } = aMap();
    tiles.getTileByID.mockReturnValue(undefined);
    askAgainForCutTiles(map)(event(CUT));
    await vi.waitFor(() => expect(tiles.getTileByID).toHaveBeenCalled());
    expect(tiles._reloadTile).not.toHaveBeenCalled();
  });

  it.each([
    ['Firefox, Safari', { name: 'InvalidStateError', message: 'other words' }],
    [
      'a browser without createImageBitmap',
      { name: 'Error', message: 'Could not load image. Please make sure to use a supported image type' },
    ],
  ])('knows a picture that cannot be opened from %s', (_, error) => {
    const { map, event } = aMap();
    expect(askAgainForCutTiles(map)(event(error))).toBe(true);
  });

  it.each([
    ['a refusal from the server', { name: 'Error', message: 'AJAXError: Bad Gateway (502)' }, 'photo'],
    ['no connection', { name: 'TypeError', message: 'Failed to fetch' }, 'photo'],
    ['a layer that is no photo', CUT, 'lines'],
    ['a layer taken off meanwhile', CUT, 'gone'],
  ])('leaves other errors as they are: %s', (_, error, sourceId) => {
    const { map, event } = aMap();
    expect(askAgainForCutTiles(map)(event(error, sourceId))).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
