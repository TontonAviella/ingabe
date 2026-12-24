import type { MapLayer } from './types';

// The satellite's maps of the land on a drone photo (src/services/land_maps.py): plants, growth, leaf water, soil moisture,
// slope. They cover the same ground, so one of a photo shows at a time (Roger, 2026-12-23).

/** In the order of the list; the first one that is on the map shows until a person chooses. */
const LAND_KINDS = ['satellite_plants', 'satellite_growth', 'satellite_leaf_water', 'satellite_soil_moisture', 'land_slope'];

export interface LandLayer {
  /** The land it is of: a drone photo's layer, or a village, cell, sector or district ("cell:Karongi:Ruganda:Kivumu"). */
  photo: string;
  kind: string;
}

export function landLayer(layer: MapLayer): LandLayer | null {
  const { analysis_kind: kind, source_layer_id: photo } = layer.metadata ?? {};
  return kind && photo && LAND_KINDS.includes(kind) ? { photo, kind } : null;
}

/** A place of the country, not a farm on a photo (admin_boundaries.unit_code). */
export const isPlace = (photo: string) => photo.includes(':');

/** A map of places alone, with no farm on it. */
export const onlyPlaces = (layers: readonly MapLayer[]) =>
  layers.length > 0 && layers.every((layer) => isPlace(landLayer(layer)?.photo ?? ''));

/** Where the days of a map of the land are asked for: a farm's by its photo, a place's by the layer itself. */
export function landDaysUrl(layerId: string, { photo, kind }: LandLayer): string {
  return `/api/layer/${isPlace(photo) ? layerId : photo}/land-maps/${kind}/days`;
}

/** The other pieces of land that give way when a map of this one is shown: a place covers the farms in it, and two places may
 * cover each other. Two farms stand side by side. */
export function landsBeside(layers: readonly MapLayer[], photo: string): string[] {
  const others = new Set(layers.flatMap((layer) => landLayer(layer)?.photo ?? []));
  return [...others].filter((other) => other !== photo && (isPlace(photo) || isPlace(other)));
}

/** Which map of this photo's land shows: the one chosen, when it is on the map; none when a person put them away. Until a person
 * chooses, a farm's shows before a place's, and of several places the one that came last; but where one was chosen (`all`), those
 * nobody chose give way to it: one map at a time. */
export function landShown(layers: readonly MapLayer[], photo: string, all: Readonly<Record<string, string>>): string | null {
  const chosen = all[photo];
  if (chosen === NO_LAND) return null;
  if (!chosen && landsBeside(layers, photo).some((other) => (all[other] ?? NO_LAND) !== NO_LAND)) return null;
  if (!chosen && isPlace(photo)) {
    const lands = layers.flatMap((layer) => landLayer(layer)?.photo ?? []);
    if (lands.some((land) => !isPlace(land)) || lands.at(-1) !== photo) return null;
  }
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

/** The figure a field carries on the map of the land that shows: its newest one, or, with `days`, its own on the day that is
 * drawn. A field that day gave no figure has none: its newest would be another day's. */
export function figureOn(
  facts: { on_map?: Record<string, string>; outline?: string | null } | null | undefined,
  kind: string | null,
  days: Record<string, string> | null,
): string {
  if (!kind || !facts) return '';
  return (days ? days[facts.outline ?? ''] : facts.on_map?.[kind]) ?? '';
}

/** The fields' figures of the day that is drawn, for the photo that day is of; null for any other photo: its newest hold. */
export const figuresOf = (
  day: { photo: string; fields: Record<string, string> | null } | null | undefined,
  photo: string | null | undefined,
): Record<string, string> | null => (day && day.photo === photo ? day.fields : null);
