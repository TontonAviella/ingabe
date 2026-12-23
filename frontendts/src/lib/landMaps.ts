import type { MapLayer } from './types';

// The satellite's maps of the land on a drone photo (src/services/land_maps.py): plants, growth, leaf water, soil moisture,
// slope. They cover the same ground, so one of a photo shows at a time (Roger, 2026-12-23).

/** In the order of the list; the first one that is on the map shows until a person chooses. */
const LAND_KINDS = ['satellite_plants', 'satellite_growth', 'satellite_leaf_water', 'satellite_soil_moisture', 'land_slope'];

export interface LandLayer {
  /** The drone photo's layer. */
  photo: string;
  kind: string;
}

export function landLayer(layer: MapLayer): LandLayer | null {
  const { analysis_kind: kind, source_layer_id: photo } = layer.metadata ?? {};
  return kind && photo && LAND_KINDS.includes(kind) ? { photo, kind } : null;
}

/** Which map of this photo's land shows: the one chosen, when it is on the map; none when a person put them away. */
export function landShown(layers: readonly MapLayer[], photo: string, chosen: string | undefined): string | null {
  if (chosen === NO_LAND) return null;
  const there = new Set(layers.map(landLayer).flatMap((land) => (land?.photo === photo ? [land.kind] : [])));
  return chosen && there.has(chosen) ? chosen : (LAND_KINDS.find((kind) => there.has(kind)) ?? null);
}

/** The kind of the land map a person sees on this photo now. */
export function landOnPhoto(layers: readonly MapLayer[], hidden: readonly string[], photo: string | null | undefined): string | null {
  const seen = layers.find((layer) => !hidden.includes(layer.id) && landLayer(layer)?.photo === photo);
  return (seen && landLayer(seen)?.kind) ?? null;
}

export const NO_LAND = 'none';

/** The drone photos these maps are made for: pictures with a place, not a file of one value a pixel. */
export const farmPhotos = (layers: readonly MapLayer[]) =>
  layers.filter((layer) => layer.type === 'raster' && layer.bounds?.length === 4 && !layer.metadata?.raster_value_stats_b1);

/** The layers of the ordinary list: all but the land maps listed under their photo (LandMaps). One whose photo is no longer on
 * the map stays, or nothing could switch it off or take it away. */
export function ordinaryLayers(layers: readonly MapLayer[]): MapLayer[] {
  const photos = new Set(farmPhotos(layers).map((photo) => photo.id));
  return layers.filter((layer) => !photos.has(landLayer(layer)?.photo ?? ''));
}
