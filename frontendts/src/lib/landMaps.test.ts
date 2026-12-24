import { describe, expect, it } from 'vitest';
import { farmPhotos, landLayer, landOnPhoto, landShown, NO_LAND, ordinaryLayers } from '@/lib/landMaps';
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
    expect(landShown(layers, 'photo', undefined)).toBe('satellite_plants');
    expect(landShown(layers, 'photo', 'satellite_soil_moisture')).toBe('satellite_soil_moisture');
    expect(landShown(layers, 'photo', NO_LAND)).toBeNull();
    // chosen but not on the map yet: the one before stays until it is
    expect(landShown(layers, 'photo', 'satellite_growth')).toBe('satellite_plants');
    expect(landShown([photo], 'photo', 'satellite_growth')).toBeNull();
    expect(landShown(layers, 'another photo', undefined)).toBeNull();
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

describe('the ordinary list of layers', () => {
  it('leaves out a land map listed under its photo, and keeps one whose photo is gone', () => {
    expect(ordinaryLayers([photo, land('satellite_plants')])).toEqual([photo]);
    expect(ordinaryLayers([land('satellite_plants')])).toEqual([land('satellite_plants')]);
  });
});
