import { apiFetch } from '@mundi/ee';
import { createRef } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import LayerList from '@/components/LayerList';
import { MayEdit } from '@/lib/mayEdit';
import type { MapData, MapLayer, MapProject } from '@/lib/types';
import { byButton, byText, findText, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
});

const photo: MapLayer = { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] };
const heights: MapLayer = { id: 'heights', name: 'Heights', type: 'raster', metadata: { raster_value_stats_b1: { min: 1700, max: 1760 } } };
const places: MapLayer = { id: 'places', name: '172 photos', type: 'vector', feature_count: 172 };

function show(layers: MapLayer[], mayEdit = true) {
  const nothing = vi.fn();
  mount(
    <MayEdit.Provider value={mayEdit}>
      <MemoryRouter>
        <LayerList
          project={{ id: 'P1', maps: ['M1'], created_on: '2026-12-16' } as MapProject}
          currentMapData={{ map_id: 'M1', project_id: 'P1', layers, changelog: [] } as MapData}
          mapRef={createRef()}
          openDropzone={nothing}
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
            background: { names: [], labels: {}, current: 'satellite', onChoose: nothing },
          }}
        />
      </MemoryRouter>
    </MayEdit.Provider>,
  );
}

describe('the layers of a map', () => {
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
