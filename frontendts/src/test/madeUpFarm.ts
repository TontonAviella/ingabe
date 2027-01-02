import type { LayerLegend } from '@/components/MapLegends';
import { isPlace, landCalled, landLayer } from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';

// Two made-up farms, each on its drone photo, two parcels and a cell, with the satellite's maps of them. No two of those maps have the same
// figure, so what stands on the screen says whose it is.

export const PARCEL = 'parcel:9/01/01/01/5854';
export const OTHER = 'parcel:9/01/01/01/77';
export const CELL = 'cell:Karongi:Ruganda:Kivumu';
export const photo: MapLayer = { id: 'photo', name: 'Murambi', type: 'raster', bounds: [29.52, -2.03, 29.53, -2.02] };
export const second: MapLayer = { id: 'second', name: 'Cyampirita', type: 'raster', bounds: [29.62, -2.03, 29.63, -2.02] };
const SHORT: Record<string, string> = { photo: 'farm', second: 'farm2', [PARCEL]: 'own', [OTHER]: 'other', [CELL]: 'cell' };

export const NAMES: Record<string, string> = { satellite_plants: 'Plants', satellite_leaf_water: 'Leaf water', satellite_growth: 'Growth' };
const KEYS: Record<string, string> = { satellite_plants: 'plants', satellite_leaf_water: 'leaf_water', satellite_growth: 'growth' };
export const COLOURS = ['#e8dfc8', '#8ca86a', '#2c6540'];
const figures = new Map<string, string>();

export function land(of: string, kind: string, figure: string): MapLayer {
  const id = `${SHORT[of]}-${kind}`;
  figures.set(id, figure);
  return {
    id,
    name: `${NAMES[kind]} - ${landCalled(of, [photo, second])}`,
    type: 'vector',
    bounds: of === 'photo' ? photo.bounds : of === 'second' ? second.bounds : [29.521, -2.028, 29.522, -2.027],
    metadata: { analysis_kind: kind, source_layer_id: of },
  };
}
export const figureOf = (layerId: string) => figures.get(layerId) ?? '';

export const FARM = [photo, land('photo', 'satellite_plants', '0.63'), land('photo', 'satellite_leaf_water', '0.22')];
export const SECOND = [second, land('second', 'satellite_plants', '0.51'), land('second', 'satellite_leaf_water', '0.18')];
export const ITS = [land(PARCEL, 'satellite_plants', '0.72'), land(PARCEL, 'satellite_leaf_water', '0.35')];
export const ITS_TOO = [land(OTHER, 'satellite_plants', '0.41'), land(OTHER, 'satellite_growth', '0.12')];
export const CELLS = [land(CELL, 'satellite_plants', '0.47'), land(CELL, 'satellite_leaf_water', '0.19')];
const ALL = [...FARM, ...SECOND, ...ITS, ...ITS_TOO, ...CELLS];

const GROWN = [
  { word: 'About the same', to: 0.4 },
  { word: 'Perhaps greener', to: 0.6 },
  { word: 'Greener', to: 1 },
];
/** A layer's own key, as the server writes it. */
export const keyOf = (layer: MapLayer): LayerLegend | undefined => {
  const of = landLayer(layer);
  if (!of) return undefined;
  return {
    title: `${NAMES[of.kind]}, 1 Jan 2027`,
    items: COLOURS.map((color) => ({ label: color, color })),
    name: `${NAMES[of.kind]} · index`,
    land: isPlace(of.photo) ? landCalled(of.photo, []) : undefined,
    when: '1 Jan 2027',
    scene: of.kind === 'satellite_plants' ? 'plants' : 'leaf_water',
    levels: [
      { name: 'Little', word: 'Little of it', to: 0.4 },
      { name: 'Much', word: 'Much of it', to: 1 },
    ],
    // a change is said finer than by the level it lies in
    ...(of.kind === 'satellite_growth' && { words: GROWN }),
    level: 1,
    word: 'Much of it',
    value: figureOf(layer.id),
    use: 'What it measures.',
    scale: { colors: COLOURS, low: 0, high: 3, low_word: 'less', high_word: 'more', mark: { at: 2, says: '' } },
  };
};

/** The list the server has of a land's maps: those it can have, each with its figure. */
export const rowsOf = (of: string) =>
  ALL.flatMap((layer) => {
    const kind = landLayer(layer)?.photo === of ? landLayer(layer)?.kind : undefined;
    if (!kind) return [];
    return [
      {
        key: KEYS[kind],
        kind,
        name: NAMES[kind],
        says: '',
        ready: true,
        colours: COLOURS,
        word: 'Much of it',
        figure: figureOf(layer.id),
        at: 0.6,
      },
    ];
  });

/** The map the server makes when one of these is asked for. */
export const madeOf = (of: string, key: string) =>
  ALL.find((layer) => landLayer(layer)?.photo === of && KEYS[landLayer(layer)?.kind ?? ''] === key);
