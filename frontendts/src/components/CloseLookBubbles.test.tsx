import { apiFetch } from '@mundi/ee';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CloseLookBubbles } from '@/components/CloseLookBubbles';
import { MapDrawer, MapDrawerProvider, useMapDrawer } from '@/components/MapDrawer';
import type { MapLayer } from '@/lib/types';
import { byButton, click, mount, unmountAll } from '@/test/dom';

vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);
const photo: MapLayer = { id: 'L1', name: 'farm', type: 'raster' };
const photos: MapLayer = { id: 'L2', name: 'tower', type: 'vector', metadata: { original_format: 'photo_zip' } };

function Screen({ layer }: { layer: MapLayer }) {
  const drawer = useMapDrawer();
  return (
    <MemoryRouter>
      <MapDrawerProvider drawer={drawer}>
        <MapDrawer drawer={drawer} />
        <CloseLookBubbles map={null} layers={[layer]} hiddenLayerIDs={[]} />
      </MapDrawerProvider>
    </MemoryRouter>
  );
}

const sent = () => fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url]) => String(url));

describe('a close look', () => {
  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  // It sends pictures of a client's land to a model outside Ingabe; it started by itself until 2026-12-16.
  it.each([
    [photo, { status: 'none', result: null }, { status: 'working', result: null }, '/api/layer/L1/close-look'],
    [photos, { photos: [], running: false, whole: true }, { photos: [], running: true, whole: true }, '/api/towers/layer/L2/close-look'],
  ])('is sent only when a person asks, who is told where the pictures go', async (layer, before, after, url) => {
    let asked = false;
    fetchMock.mockImplementation(async (_, init) => {
      asked ||= init?.method === 'POST';
      return new Response(JSON.stringify(asked ? after : before), { status: 200 });
    });
    mount(<Screen layer={layer} />);
    await vi.waitFor(() => expect(byButton('Take a close look')).not.toBeNull());
    expect(document.body.textContent).toContain('an AI model outside Ingabe');
    expect(sent()).toEqual([]);
    click(byButton('Take a close look') as HTMLButtonElement);
    await vi.waitFor(() => expect(document.body.textContent).toContain('is on its way'));
    expect(sent()).toEqual([url]);
  });
});
