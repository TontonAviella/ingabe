import type { StyleSpecification } from 'maplibre-gl';
import { expect, it } from 'vitest';
import { onBackground } from '@/lib/background';

const satellite: StyleSpecification = {
  version: 8,
  sources: { 'esri-satellite': { type: 'raster', tiles: ['s'] } },
  layers: [{ id: 'satellite', type: 'raster', source: 'esri-satellite' }],
};
const streets: StyleSpecification = {
  version: 8,
  glyphs: 'letters',
  sources: { openmaptiles: { type: 'vector', url: 'v' } },
  layers: [
    { id: 'background', type: 'background', paint: { 'background-color': '#f8f4f0' } },
    { id: 'roads', type: 'line', source: 'openmaptiles', 'source-layer': 'transportation' },
  ],
};
const farm: StyleSpecification = {
  version: 8,
  metadata: { farm: 'kept' },
  sources: { ...satellite.sources, plots: { type: 'geojson', data: { type: 'FeatureCollection', features: [] } } },
  layers: [...satellite.layers, { id: 'plots', type: 'line', source: 'plots' }],
};
const ids = (style: StyleSpecification) => style.layers.map((layer) => layer.id);

it('puts the farm on the street map', () => {
  const now = onBackground(farm, streets, 'openfreemap');
  expect(ids(now)).toEqual(['background', 'roads', 'plots']);
  expect(Object.keys(now.sources)).toEqual(['openmaptiles', 'plots']);
  expect(now.metadata).toEqual({ farm: 'kept', current_basemap: 'openfreemap' });
});

it('leaves nothing of the street map over the satellite picture', () => {
  const back = onBackground(onBackground(farm, streets, 'openfreemap'), satellite, 'esri_satellite');
  expect(ids(back)).toEqual(['satellite', 'plots']);
  expect(Object.keys(back.sources)).toEqual(['esri-satellite', 'plots']);
});
