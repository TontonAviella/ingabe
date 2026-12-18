import { apiFetch } from '@mundi/ee';
import type { Map as MLMap } from 'maplibre-gl';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CountedPlants } from '@/components/CountedPlants';
import type { MapLayer } from '@/lib/types';
import { findBy, mount, unmountAll } from '@/test/dom';

// The server is a fake of get_counted_plants (src/routes/field_tap_routes.py): the plants of every count kept on
// the photo. The map is a fake that keeps what each source was given and can play a new style wiping it.
vi.mock('@mundi/ee', () => ({ apiFetch: vi.fn() }));
const fetchMock = vi.mocked(apiFetch);

const plant = (lon: number): GeoJSON.Feature => ({ type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [lon, -2] } });

function fakeMap() {
  const handlers = new Map<string, (() => void)[]>();
  const sources = new Map<string, GeoJSON.FeatureCollection>();
  const layers: { id: string; minzoom?: number; paint?: Record<string, unknown> }[] = [];
  const shown = new Map<string, string>(); // each layer's visibility, as last set
  const map = {
    on: (name: string, fn: () => void) => handlers.set(name, [...(handlers.get(name) ?? []), fn]),
    off: (name: string, fn: () => void) =>
      handlers.set(
        name,
        (handlers.get(name) ?? []).filter((h) => h !== fn),
      ),
    once: vi.fn(),
    isStyleLoaded: () => true,
    getSource: (id: string) => (sources.has(id) ? { setData: (d: GeoJSON.FeatureCollection) => void sources.set(id, d) } : undefined),
    addSource: (id: string) => void sources.set(id, { type: 'FeatureCollection', features: [] }),
    addLayer: (layer: (typeof layers)[number]) => void layers.push(layer),
    setLayoutProperty: (id: string, _name: string, value: string) => void shown.set(id, value),
  };
  return {
    map: map as unknown as MLMap,
    sources,
    layers,
    shown,
    /** A new style (another basemap, a layer shown or hidden) wipes every source and layer, then says so. */
    newStyle: () => {
      sources.clear();
      layers.length = 0;
      for (const fn of handlers.get('style.load') ?? []) fn();
    },
  };
}

const photo = { id: 'L1', type: 'raster' } as MapLayer;
afterEach(() => {
  unmountAll();
  fetchMock.mockReset();
});

describe('CountedPlants', () => {
  it('draws a white ring for each kept plant, and draws them again after a new style wipes the map', async () => {
    fetchMock.mockImplementation(
      async () =>
        new Response(JSON.stringify({ type: 'FeatureCollection', features: [plant(30), plant(30.1)], counting: false }), {
          headers: { 'Content-Type': 'application/json' },
        }),
    );
    const { map, sources, layers, shown, newStyle } = fakeMap();
    mount(<CountedPlants map={map} layers={[photo]} hiddenLayerIDs={[]} />);
    await findBy(() => (sources.get('counted-plants')?.features.length === 2 ? true : null), 'the plants drawn');
    expect(String(fetchMock.mock.calls[0][0])).toBe('/api/layer/L1/field-taps/plants');
    expect(layers).toHaveLength(1);
    expect(layers[0].paint?.['circle-stroke-color']).toBe('#FFFFFF');
    expect(layers[0].minzoom).toBe(17); // not drawn where one plant cannot be told from the next
    expect(shown.get('counted-plants-rings')).toBe('visible');
    newStyle();
    expect(sources.get('counted-plants')?.features).toHaveLength(2);
    expect(layers).toHaveLength(1);
  });

  it('draws nothing, and shows no legend, while the photo is hidden', async () => {
    const { map, sources, shown } = fakeMap();
    mount(<CountedPlants map={map} layers={[photo]} hiddenLayerIDs={['L1']} />);
    await new Promise((r) => setTimeout(r, 50));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(sources.get('counted-plants')?.features ?? []).toHaveLength(0);
    expect(shown.get('counted-plants-rings')).toBe('none'); // its legend goes with it
  });
});
