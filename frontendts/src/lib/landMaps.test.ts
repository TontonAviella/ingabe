import { describe, expect, it } from 'vitest';
import {
  farmPhotos,
  farmToGoBackTo,
  keptOnceShown,
  kindLike,
  landAbout,
  landCalled,
  landDaysUrl,
  landInFocus,
  landLayer,
  landOnPhoto,
  landShown,
  landsBeside,
  landsOn,
  landWithin,
  NO_LAND,
  onlyPlaces,
  ordinaryLayers,
  ownReading,
  reasonAlone,
  shareAlong,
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
    const farms = [photo, { ...photo, id: 'second' }, land('satellite_plants'), land('satellite_plants', 'second')];
    expect(landShown(farms, 'second', { photo: 'satellite_plants' })).toBe('satellite_plants');
  });

  it('waits to be asked for where its drone photo was taken off this map, while there is other land', () => {
    const gone = land('satellite_plants', 'gone');
    expect(landShown([photo, land('satellite_plants'), gone], 'gone', {})).toBeNull();
    expect(landShown([photo, land('satellite_plants'), gone], 'gone', { gone: 'satellite_plants' })).toBe('satellite_plants');
    expect(landShown([gone], 'gone', {})).toBe('satellite_plants');
    expect(landShown([cell, gone], 'gone', {})).toBeNull();
    expect(landShown([cell, gone], 'cell:Karongi:Ruganda:Kivumu', {})).toBe('satellite_plants'); // and the map is not bare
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

  it('is not in the ordinary list: its maps have the list of its land, where they can be taken away', () => {
    expect(ordinaryLayers([photo, land('satellite_plants'), cell])).toEqual([photo]);
  });
});

describe('what is kept of each land once a map of one shows', () => {
  const cell = land('satellite_plants', 'cell:Karongi:Ruganda:Kivumu');
  const parcel = land('satellite_plants', 'parcel:9/01/01/01/12');
  const second = { ...photo, id: 'second', name: 'Cyampirita' };
  const layers = [photo, second, land('satellite_plants'), land('satellite_plants', 'second'), cell, parcel];
  const after = (all: Record<string, string>, of: string, kind = 'satellite_plants') => ({
    ...all,
    ...keptOnceShown(layers, all, of, kind),
  });
  const shows = (all: Record<string, string>) => landsOn(layers).filter((one) => landShown(layers, one, all));

  it('puts away all that lies under a parcel, and brings every farm back that had given way to it', () => {
    const open = after({}, 'parcel:9/01/01/01/12');
    expect(shows(open)).toEqual(['parcel:9/01/01/01/12']);
    expect(farmToGoBackTo(layers, open)).toBe('photo');
    expect(shows(after(open, 'photo'))).toEqual(['photo', 'second']);
  });

  it('brings back no farm whose maps a person had put away', () => {
    const open = after({ second: NO_LAND }, 'parcel:9/01/01/01/12');
    expect(shows(after(open, 'photo'))).toEqual(['photo']);
    const other = after({ photo: NO_LAND }, 'parcel:9/01/01/01/12');
    expect(farmToGoBackTo(layers, other)).toBe('second'); // the one that showed, not the first
  });

  it('remembers the farms through a second parcel or place', () => {
    const open = after(after({}, 'parcel:9/01/01/01/12'), 'cell:Karongi:Ruganda:Kivumu');
    expect(shows(open)).toEqual(['cell:Karongi:Ruganda:Kivumu']);
    expect(shows(after(open, 'second'))).toEqual(['photo', 'second']);
  });
});

describe('the land the map speaks of', () => {
  const cell = land('satellite_plants', 'cell:Karongi:Ruganda:Kivumu');
  const district = land('satellite_soil_moisture', 'district:Karongi');
  const layers = [photo, land('satellite_plants'), cell, district];

  it('is one whose map shows: the one asked for last, else the first; where none shows, the one asked for last', () => {
    expect(landInFocus(layers, {}, null)).toBe('photo');
    expect(landInFocus(layers, { 'district:Karongi': 'satellite_soil_moisture' }, null)).toBe('district:Karongi');
    // the farm was asked for, and its maps are not here yet: the key beside the district's colours never said "Whole farm"
    expect(landInFocus(layers, { 'district:Karongi': 'satellite_soil_moisture' }, 'photo')).toBe('district:Karongi');
    expect(landInFocus(layers, { photo: NO_LAND }, 'district:Karongi')).toBe('district:Karongi');
    expect(landInFocus(layers, {}, 'parcel:taken/off')).toBe('photo'); // asked for, and no longer on the map
    expect(landInFocus([photo], {}, null)).toBe('photo'); // a farm none of whose maps is drawn yet
    expect(landInFocus([], {}, null)).toBeNull();
  });

  it('can be a farm that has no map yet in the list, not in the key', () => {
    expect(landsOn([photo, cell])).toEqual(['photo', 'cell:Karongi:Ruganda:Kivumu']);
    expect(landsOn([photo, cell], true)).toEqual(['cell:Karongi:Ruganda:Kivumu']);
  });

  it('keeps the kind of map that was looked at where the other land has it', () => {
    expect(kindLike(layers, 'district:Karongi', 'satellite_plants')).toBe('satellite_soil_moisture'); // the only one it has
    expect(kindLike(layers, 'photo', 'satellite_plants')).toBe('satellite_plants');
    expect(kindLike([photo], 'photo', 'satellite_plants')).toBeNull();
  });

  it('reads an open field only on its own farm, on the day that is drawn, and where it has a figure', () => {
    const own = { name: 'Field 7', photo: 'photo', on_map: { satellite_plants: '0.61' }, drawn: { satellite_plants: 0.7 }, outline: 'a' };
    expect(ownReading(own, 'photo', 'satellite_plants', null)).toEqual({ figure: '0.61', at: 0.7 });
    expect(ownReading(own, 'photo', 'satellite_plants', { fields: { a: '0.36' }, at: { a: 0.4 } })).toEqual({ figure: '0.36', at: 0.4 });
    expect(ownReading(own, 'photo', 'satellite_plants', { fields: {}, at: {} })).toBeNull(); // clouds hid it that day: not its newest
    expect(ownReading(own, 'photo', 'satellite_leaf_water', null)).toBeNull();
    expect(ownReading(own, 'district:Karongi', 'satellite_plants', null)).toBeNull();
    expect(ownReading(null, 'photo', 'satellite_plants', null)).toBeNull();
  });
});

describe('what a farm is called', () => {
  it('is its map’s name where there are two, also once its drone photo was taken off', () => {
    const own = { ...land('satellite_plants'), name: 'Plants (NDVI) - Murambi - north' };
    expect(landCalled('photo', [photo, own])).toBe('Whole farm');
    expect(landCalled('photo', [photo, own, { ...photo, id: 'second', name: 'Cyampirita' }])).toBe('Murambi');
    expect(landCalled('photo', [own])).toBe('Murambi - north');
  });
});

describe('the ordinary list of layers', () => {
  it('leaves out a land map listed under its photo, and keeps one whose photo is gone', () => {
    expect(ordinaryLayers([photo, land('satellite_plants')])).toEqual([photo]);
    expect(ordinaryLayers([land('satellite_plants')])).toEqual([land('satellite_plants')]);
  });
});

describe('a parcel or a place in words', () => {
  it('is named in full before a question, the smallest first, as Sage reads it', () => {
    expect(landAbout('parcel:9/01/01/01/12')).toBe('Parcel 9/01/01/01/12:');
    expect(landAbout('village:Karongi:Ruganda:Kivumu:Murambi')).toBe('Murambi village, Kivumu cell, Ruganda sector, Karongi district:');
    expect(landAbout('sector:Karongi:Ruganda')).toBe('Ruganda sector, Karongi district:');
    expect(landAbout('district:Karongi')).toBe('Karongi district:');
  });

  it('is told from another of its name by where it lies, a parcel by its whole number', () => {
    expect(landWithin('parcel:9/01/01/01/12')).toBe('9/01/01/01/12');
    expect(landWithin('cell:Karongi:Ruganda:Kivumu')).toBe('Ruganda, Karongi');
    expect(landWithin('photo')).toBe('');
  });

  it('is not named twice where a reason stands under its name', () => {
    expect(reasonAlone('Parcel 9/01/01/01/12 is too narrow for the satellite: most of it.')).toBe(
      'Too narrow for the satellite: most of it.',
    );
    expect(reasonAlone('Parcel 9/01/01/01/12 lies on the water: too little of it is land for a figure.')).toMatch(/^Lies on the water/);
    expect(reasonAlone('The archive is away.')).toBe('The archive is away.');
  });

  it('has its mark inside the strip, whatever the figure', () => {
    expect([-1, 0, 5, 10, 12].map((value) => shareAlong(value, 0, 10))).toEqual([0, 0, 0.5, 1, 1]);
    expect(shareAlong(3, 2, 2)).toBe(0); // a strip without a length
  });
});
