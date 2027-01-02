import { apiFetch } from '@mundi/ee';
import { createRef } from 'react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { type ExternalToast, toast } from 'sonner';
import { afterEach, describe, expect, it, vi } from 'vitest';
import LayerList from '@/components/LayerList';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { MayEdit } from '@/lib/mayEdit';
import type { MapData, MapLayer, MapProject } from '@/lib/types';
import { byButton, byText, click, findButton, findRole, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
vi.mock('sonner', () => ({ toast: Object.assign(vi.fn(), { error: vi.fn(), success: vi.fn(), info: vi.fn() }) }));
const fetchMock = vi.mocked(apiFetch);

afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
  vi.mocked(toast).mockClear();
  vi.mocked(toast.error).mockClear();
  vi.mocked(toast.info).mockClear();
});

const photo: MapLayer = { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] };
const heights: MapLayer = { id: 'heights', name: 'Heights', type: 'raster', metadata: { raster_value_stats_b1: { min: 1700, max: 1760 } } };
const places: MapLayer = { id: 'places', name: '172 photos', type: 'vector', feature_count: 172 };

let turned: unknown[] = [];

function show(layers: MapLayer[], mayEdit = true, parcels?: [boolean, (on: boolean) => void], focus: string | null = null) {
  let at = '';
  const Where = () => {
    at = useLocation().pathname;
    return null;
  };
  const land = {
    focus,
    shown: () => (focus ? 'satellite_plants' : null),
    drawn: () => null,
    show: (...now: unknown[]) => turned.push(now),
    go: vi.fn(),
    leave: (photo: string) => turned.push(['left', photo]),
  } as unknown as LandChoice;
  const nothing = vi.fn();
  mount(
    <MayEdit.Provider value={mayEdit}>
      <MemoryRouter>
        <Where />
        <LayerList
          land={focus ? land : undefined}
          project={{ id: 'P1', maps: ['M1'], created_on: '2026-12-16' } as MapProject}
          currentMapData={{ map_id: 'M1', project_id: 'P1', layers, changelog: [] } as MapData}
          mapRef={createRef()}
          openDropzone={nothing}
          addTakenPhotos={nothing}
          activeActions={[]}
          readyState={1}
          isInConversation={false}
          setShowAttributeTable={nothing}
          setSelectedLayer={nothing}
          updateMapData={nothing}
          layerSymbols={{}}
          hiddenLayerIDs={[]}
          toggleLayerVisibility={nothing}
          errors={[]}
          ground={{
            borders: [true, nothing],
            hills: [false, nothing],
            parcels,
            background: { names: [], labels: {}, current: 'satellite', onChoose: nothing },
          }}
        />
      </MemoryRouter>
    </MayEdit.Provider>,
  );
  return () => at;
}

describe('the layers of a map', () => {
  it('offers the parcels of the land register only where a photo has them', async () => {
    fetchMock.mockImplementation(async () => new Response('{}'));
    show([photo]);
    await findText('Borders');
    expect(byText('Parcels')).toBeNull();
    unmountAll();
    const turn = vi.fn();
    show([photo], true, [false, turn]);
    await findText('Parcels');
    click(document.querySelector('[aria-label="Show layer Parcels"]') as HTMLButtonElement);
    expect(turn).toHaveBeenCalledWith(true);
  });

  it('says under a photo which day it was flown, and asks no day of heights or of points', async () => {
    fetchMock.mockImplementation(
      async () =>
        new Response(JSON.stringify({ flown_on: '2026-11-30', said: '30 November 2026', file_day: null }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    );
    show([photo, heights, places]);
    await findText('Flown 30 November 2026');
    const asked = fetchMock.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('flown-on'));
    expect(asked).toEqual(['/api/layer/photo/field-taps/flown-on']);
  });

  it('takes a layer off at once and offers to put it back', async () => {
    const sent: string[] = [];
    fetchMock.mockImplementation(async (input, init) => {
      if (init?.method) sent.push(`${init.method} ${String(input)}`);
      return new Response(JSON.stringify(init?.method === 'DELETE' ? { dag_child_map_id: 'M2', layer_name: '172 photos' } : {}));
    });
    show([photo, places]);
    const options = await findButton('Options for 172 photos');
    options.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    click(await findRole('menuitem', 'Remove from this map'));
    await vi.waitFor(() => expect(toast).toHaveBeenCalledWith('“172 photos” is off this map', expect.anything()));
    const back = (vi.mocked(toast).mock.calls[0][1] as ExternalToast).action as { label: string; onClick: () => void };
    expect(back.label).toBe('Put it back');
    back.onClick();
    await vi.waitFor(() => expect(sent).toEqual(['DELETE /api/maps/M1/layer/places', 'PUT /api/maps/M2/layer/places']));
  });

  it('says when a layer could not be put back, and offers to try again', async () => {
    let failing = true;
    fetchMock.mockImplementation(async (_, init) => {
      if (init?.method === 'PUT' && failing) return new Response('{}', { status: 502 });
      return new Response(JSON.stringify(init?.method === 'DELETE' ? { dag_child_map_id: 'M2', layer_name: '172 photos' } : {}));
    });
    show([places]);
    const options = await findButton('Options for 172 photos');
    options.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    click(await findRole('menuitem', 'Remove from this map'));
    await vi.waitFor(() => expect(toast).toHaveBeenCalled());
    const actionOf = (mock: { mock: { calls: unknown[][] } }) =>
      (mock.mock.calls.at(-1)?.[1] as ExternalToast).action as { label: string; onClick: () => void };
    actionOf(vi.mocked(toast)).onClick();
    await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith("Couldn't put the layer back. Try again.", expect.anything()));
    const again = actionOf(vi.mocked(toast.error));
    expect(again.label).toBe('Try again');
    failing = false;
    again.onClick();
    const puts = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'PUT').map(([url]) => url);
    await vi.waitFor(() => expect(puts()).toEqual(['/api/maps/M2/layer/places', '/api/maps/M2/layer/places']));
    expect(toast.error).toHaveBeenCalledTimes(1);
  });

  it('keeps a layer that could not be taken off, and says so', async () => {
    fetchMock.mockImplementation(async (_, init) => new Response('{}', { status: init?.method === 'DELETE' ? 500 : 200 }));
    show([photo, places]);
    (await findButton('Options for 172 photos')).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    click(await findRole('menuitem', 'Remove from this map'));
    await vi.waitFor(() => expect(vi.mocked(toast.error).mock.calls).toEqual([["Couldn't remove the layer. Try again."]]));
    expect(toast).not.toHaveBeenCalled();
    expect(byButton('Options for 172 photos')).not.toBeNull();
  });

  it('goes to a layer whose place the server had to look up, and tells a failed look-up from a layer without a place', async () => {
    const answers = [
      new Response('{}', { status: 500 }),
      new Response('{"detail":"Could not compute bounds for this layer"}', { status: 404 }),
    ];
    fetchMock.mockImplementation(async (url) => (String(url).endsWith('/bounds') ? (answers.shift() as Response) : new Response('{}')));
    show([places]);
    const go = async () => {
      (await findButton('Options for 172 photos')).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      click(await findRole('menuitem', 'Go to this layer'));
    };
    await go();
    await vi.waitFor(() => expect(toast.error).toHaveBeenCalledWith("Couldn't look up where this layer lies. Try again."));
    expect(toast.info).not.toHaveBeenCalled();
    await go();
    await vi.waitFor(() => expect(toast.info).toHaveBeenCalledWith('Ingabe does not know where this layer lies.'));
    expect(toast.error).toHaveBeenCalledTimes(1);
  });

  it('takes all the maps of a parcel off at once, and offers to put the parcel back', async () => {
    const sent: string[] = [];
    fetchMock.mockImplementation(async (input, init) => {
      if (init?.method) sent.push(`${init.method} ${String(input)}`);
      return new Response(
        JSON.stringify(init?.method === 'DELETE' ? { dag_child_map_id: `M${sent.length + 1}`, layer_name: '' } : { maps: [] }),
      );
    });
    const its = (kind: string): MapLayer => ({
      id: kind,
      name: kind,
      type: 'vector',
      metadata: { analysis_kind: kind, source_layer_id: 'parcel:9/01/01/01/5854' },
    });
    const PARCEL = 'parcel:9/01/01/01/5854';
    turned = [];
    const went = show([photo, its('satellite_plants'), its('land_slope')], true, undefined, PARCEL);
    click(await findButton('Take Parcel 5854 off this map'));
    expect(turned).toEqual([['left', PARCEL]]); // at once: the farm's map, which had given way to it, is back
    await vi.waitFor(() => expect(toast).toHaveBeenCalledWith('Parcel 5854 is off this map', expect.anything()));
    expect(went()).toBe('/project/P1/M3'); // the map the last one left
    const back = (vi.mocked(toast).mock.calls[0][1] as ExternalToast).action as { label: string; onClick: () => void };
    back.onClick();
    await vi.waitFor(() =>
      expect(sent).toEqual([
        'DELETE /api/maps/M1/layer/satellite_plants',
        'DELETE /api/maps/M2/layer/land_slope',
        'PUT /api/maps/M3/layer/satellite_plants',
        'PUT /api/maps/M3/layer/land_slope',
      ]),
    );
    await vi.waitFor(() => expect(turned.at(-1)).toEqual([PARCEL, 'satellite_plants']));
  });

  it('opens the camera and the place for a document from "Add a photo or file", and closes them again', async () => {
    fetchMock.mockImplementation(async () => new Response('{}'));
    const phone = { addEventListener: vi.fn(), removeEventListener: vi.fn() };
    vi.stubGlobal('matchMedia', (asked: string) => ({ ...phone, matches: asked === '(pointer: coarse)' })); // only a phone has a camera
    show([photo]);
    for (const [item, title] of [
      [/^Add a document for Sage/, 'Add a document for Sage'],
      [/^Take a photo/, 'Take a photo'],
    ] as const) {
      (await findButton('Add a photo or file')).dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      click(await findRole('menuitem', item));
      await findText(title, 'h2');
      click(await findButton('Close'));
      await vi.waitFor(() => expect(byText(title, 'h2')).toBeNull());
    }
    vi.unstubAllGlobals();
  });

  it('lets a person who may only look switch layers on and off, and change none', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 404 }));
    show([photo, places], false);
    await findText('Murambi');
    expect(byButton('Hide layer Murambi')).not.toBeNull();
    expect(document.querySelector('input[aria-label="Layer name"]')).toBeNull();
    expect(byButton('Add a photo or file')).toBeNull();
  });

  it('does not repeat a number the name says already', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 404 }));
    show([places, { ...places, id: 'plots', name: 'Plots', feature_count: 17 }]);
    await findText('17');
    expect(byText('172')).toBeNull();
  });
});
