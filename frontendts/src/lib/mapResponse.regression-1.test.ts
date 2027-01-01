import { describe, expect, it } from 'vitest';
import { parseMapResponse } from './mapResponse';

describe('map response contract regression', () => {
  it('rejects a final auth error instead of treating it as map data', async () => {
    const response = new Response(JSON.stringify({ detail: 'Token expired' }), {
      status: 401,
      headers: { 'content-type': 'application/json' },
    });

    await expect(parseMapResponse(response)).rejects.toThrow('Your session ended. Refresh the page to sign in again.');
  });

  it('rejects malformed success payloads before MapLibre renders', async () => {
    const response = new Response(JSON.stringify({ map_id: 'Mbad' }), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });

    await expect(parseMapResponse(response)).rejects.toThrow('invalid shape');
  });

  it.each([
    { map_id: 'Mbad', project_id: 'Pbad', layers: 'not-an-array', changelog: [] },
    { map_id: 'Mbad', project_id: 'Pbad', layers: [], changelog: 'not-an-array' },
    { map_id: 'Mbad', project_id: 'Pbad', layers: [], changelog: [{ message: 'edit' }] },
  ])('rejects nested payload values that would crash map rendering', async (payload) => {
    const response = new Response(JSON.stringify(payload), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });

    await expect(parseMapResponse(response)).rejects.toThrow('invalid shape');
  });

  it('opens the map although one layer has no edges, no details or is no layer', async () => {
    const good = { id: 'L1', name: 'Photo', type: 'raster', bounds: [29.5, -2.1, 29.6, -2], metadata: { width: 9 } };
    const bare = { id: 'L2', name: 'No edges', type: 'raster' };
    const payload = {
      map_id: 'M',
      project_id: 'P',
      changelog: [],
      layers: [
        good,
        { ...bare, bounds: null, metadata: null },
        { ...bare, bounds: [Number.NaN], metadata: 'x' },
        { ...bare, bounds: [] },
        null,
        { name: 'no id' },
      ],
    };
    const response = new Response(JSON.stringify(payload), { status: 200, headers: { 'content-type': 'application/json' } });

    expect((await parseMapResponse(response)).layers).toEqual([good, bare, bare, bare]);
  });

  it('accepts a valid empty map', async () => {
    const payload = { map_id: 'Mgood', project_id: 'Pgood', layers: [], changelog: [] };
    const response = new Response(JSON.stringify(payload), {
      status: 200,
      headers: { 'content-type': 'application/json' },
    });

    await expect(parseMapResponse(response)).resolves.toEqual(payload);
  });
});
