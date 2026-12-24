import { describe, expect, it } from 'vitest';
import {
  farmPhotos,
  landDaysUrl,
  landLayer,
  landOnPhoto,
  landShown,
  landsBeside,
  NO_LAND,
  onlyPlaces,
  ordinaryLayers,
} from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';

const photo: MapLayer = { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] };
const land = (kind: string, of = 'photo'): MapLayer => ({
  id: `L${kind}`,
  name: kind,
  type: 'vector',
  metadata: { analysis_kind: kind, source_layer_id: of },
});

describe('the maps of a photo’s land', () => {
  it('knows them by what they are, and nothing else for one', () => {
    expect(landLayer(land('satellite_growth'))).toEqual({ photo: 'photo', kind: 'satellite_growth' });
    expect(landLayer(photo)).toBeNull();
    expect(landLayer(land('risk_cells'))).toBeNull();
  });

  it('shows one: the one chosen, else plants first, and none when they were put away', () => {
    const layers = [photo, land('satellite_soil_moisture'), land('satellite_plants')];
    expect(landShown(layers, 'photo', {})).toBe('satellite_plants');
    expect(landShown(layers, 'photo', { photo: 'satellite_soil_moisture' })).toBe('satellite_soil_moisture');
    expect(landShown(layers, 'photo', { photo: NO_LAND })).toBeNull();
    // chosen but not on the map yet: the one before stays until it is
    expect(landShown(layers, 'photo', { photo: 'satellite_growth' })).toBe('satellite_plants');
    expect(landShown([photo], 'photo', { photo: 'satellite_growth' })).toBeNull();
    expect(landShown(layers, 'another photo', {})).toBeNull();
  });

  it('is the one a person sees now', () => {
    const layers = [photo, land('satellite_plants'), land('satellite_growth')];
    expect(landOnPhoto(layers, ['Lsatellite_plants'], 'photo')).toBe('satellite_growth');
    expect(landOnPhoto(layers, ['Lsatellite_plants', 'Lsatellite_growth'], 'photo')).toBeNull();
    expect(landOnPhoto(layers, [], 'another photo')).toBeNull();
  });

  it('is made for drone photos, not for a file of heights or for shapes', () => {
    const heights: MapLayer = { ...photo, id: 'heights', metadata: { raster_value_stats_b1: { min: 1, max: 2 } } };
    expect(farmPhotos([photo, heights, land('satellite_plants')]).map((l) => l.id)).toEqual(['photo']);
  });
});

describe('the map of a village, a cell, a sector or a district', () => {
  const cell = land('satellite_plants', 'cell:Karongi:Ruganda:Kivumu');
  const district = land('satellite_plants', 'district:Karongi');

  it('waits behind a farm until it is asked for, and of two places the last one shows', () => {
    expect(landShown([photo, land('satellite_plants'), cell], 'cell:Karongi:Ruganda:Kivumu', {})).toBeNull();
    expect(
      landShown([photo, land('satellite_plants'), cell], 'cell:Karongi:Ruganda:Kivumu', {
        'cell:Karongi:Ruganda:Kivumu': 'satellite_plants',
      }),
    ).toBe('satellite_plants');
    expect(landShown([cell, district], 'cell:Karongi:Ruganda:Kivumu', {})).toBeNull();
    expect(landShown([cell, district], 'district:Karongi', {})).toBe('satellite_plants');
  });

  it('gives way to a place that was chosen, also when it came later: one map at a time', () => {
    const chosen = { 'cell:Karongi:Ruganda:Kivumu': 'satellite_plants' };
    expect(landShown([cell, district], 'district:Karongi', chosen)).toBeNull();
    expect(landShown([photo, land('satellite_plants'), cell], 'photo', chosen)).toBeNull();
    expect(landShown([cell, district], 'district:Karongi', { 'cell:Karongi:Ruganda:Kivumu': NO_LAND })).toBe('satellite_plants');
    expect(landShown([photo, land('satellite_plants'), land('satellite_plants', 'second')], 'second', { photo: 'satellite_plants' })).toBe(
      'satellite_plants',
    );
  });

  it('puts away what it covers; two farms stay side by side', () => {
    const layers = [photo, land('satellite_plants'), land('satellite_plants', 'second'), cell, district];
    expect(landsBeside(layers, 'district:Karongi')).toEqual(['photo', 'second', 'cell:Karongi:Ruganda:Kivumu']);
    expect(landsBeside(layers, 'photo')).toEqual(['cell:Karongi:Ruganda:Kivumu', 'district:Karongi']);
  });

  it('is the whole map, not a whole farm, when there is no farm on it', () => {
    expect([[cell, district], [photo, cell], [photo], []].map(onlyPlaces)).toEqual([true, false, false, false]);
  });

  it('is asked for its days by its own layer: its newest is the day it was drawn on', () => {
    const of = (layer: MapLayer) => landDaysUrl(layer.id, landLayer(layer) ?? { photo: '', kind: '' });
    expect(of(cell)).toBe('/api/layer/Lsatellite_plants/land-maps/satellite_plants/days');
    expect(of(land('satellite_growth'))).toBe('/api/layer/photo/land-maps/satellite_growth/days');
  });

  it('stands in the ordinary list, where it can be switched off or taken away', () => {
    expect(ordinaryLayers([photo, land('satellite_plants'), cell])).toEqual([photo, cell]);
  });
});

describe('the ordinary list of layers', () => {
  it('leaves out a land map listed under its photo, and keeps one whose photo is gone', () => {
    expect(ordinaryLayers([photo, land('satellite_plants')])).toEqual([photo]);
    expect(ordinaryLayers([land('satellite_plants')])).toEqual([land('satellite_plants')]);
  });
});
