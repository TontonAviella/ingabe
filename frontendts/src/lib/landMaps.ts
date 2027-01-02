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

/** What a layer is called where the land it is of is said beside it: "Plants (NDVI) - Murambi" is "Plants (NDVI)". */
export const shortName = (layer: MapLayer | undefined) => (layer && landLayer(layer) ? layer.name.split(' - ')[0] : layer?.name);

/** Why a parcel has no map, for where its name stands above it already: "Parcel 1/02/03/04/5 is too narrow for the satellite: …". */
export function reasonAlone(why: string): string {
  const said = why.replace(/^Parcel [\d/]+ (?:is )?/, '');
  return said.charAt(0).toUpperCase() + said.slice(1);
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

/** What is kept of a land in place of a kind of map. A person put its maps away: */
export const NO_LAND = 'none';
/** or, of a farm, a parcel's or a place's map took their place, and they are back when that one goes. */
const GAVE_WAY = 'gave way';
const isAway = (kept: string | undefined) => !kept || kept === NO_LAND || kept === GAVE_WAY;

/** What is kept of each land once this map of one of them shows: one map at a time (`landsBeside`), and the farms that had given way to a
 * place are back with the first of them. */
export function keptOnceShown(
  layers: readonly MapLayer[],
  all: Readonly<Record<string, string>>,
  photo: string,
  kind: string,
): Record<string, string> {
  const now: Record<string, string> = { [photo]: kind };
  const beside = landsBeside(layers, photo);
  for (const other of new Set(layers.flatMap((layer) => landLayer(layer)?.photo ?? []))) {
    if (beside.includes(other))
      now[other] = !isPlace(other) && (all[other] === GAVE_WAY || landShown(layers, other, all)) ? GAVE_WAY : NO_LAND;
    else if (other !== photo && all[other] === GAVE_WAY) now[other] = kindLike(layers, other, kind) ?? NO_LAND;
  }
  return now;
}

/** The farm that a parcel's or a place's map gives its place back to: the first one that had given way to it, else the first with maps. */
export function farmToGoBackTo(layers: readonly MapLayer[], all: Readonly<Record<string, string>>): string | undefined {
  const farms = landsOn(layers, true).filter((land) => !isPlace(land));
  return farms.find((farm) => all[farm] === GAVE_WAY) ?? farms[0];
}

/** Which map of this photo's land shows: the one chosen, when it is on the map; none when it was put away. Until a person
 * chooses, a farm's shows and a place's does not, also where the farm has only its drone map; on a map of places alone it is the one that
 * came last. A map whose drone photo was taken off waits to be asked for while there is other land. Where one was chosen (`all`), those
 * nobody chose give way to it: one map at a time. */
export function landShown(layers: readonly MapLayer[], photo: string, all: Readonly<Record<string, string>>): string | null {
  const chosen = all[photo];
  if (chosen && isAway(chosen)) return null;
  if (!chosen) {
    if (landsBeside(layers, photo).some((other) => !isAway(all[other]))) return null;
    const lands = landsOn(layers);
    if (!isPlace(photo) && lands.length > 0 && !layers.some((layer) => layer.id === photo)) return null;
    const last = layers
      .flatMap((layer) => landLayer(layer)?.photo ?? [])
      .filter(isPlace)
      .at(-1);
    if (isPlace(photo) && (lands.some((land) => !isPlace(land)) || last !== photo)) return null;
  }
  const there = new Set(layers.map(landLayer).flatMap((land) => (land?.photo === photo ? [land.kind] : [])));
  return chosen && there.has(chosen) ? chosen : (LAND_KINDS.find((kind) => there.has(kind)) ?? null);
}

// One piece of land at a time is what the key on the map, its tabs and the list under Layers speak of, and each of them names it. Until
// 2027-01-02 the key of a farm said no name, and the maps of a parcel Sage had been asked about lay in the ordinary list: Roger tapped
// "Leaf water" for the parcel and got the farm's ("there's no messy for Users to confuse Cards on different parcels").

/** The pieces of land this map can speak of: its farms, then the parcels and places that have a map here. `drawn`: only those that do. */
export function landsOn(layers: readonly MapLayer[], drawn = false): string[] {
  const have = layers.flatMap((layer) => landLayer(layer)?.photo ?? []);
  const farms = farmPhotos(layers).map((photo) => photo.id);
  return [...new Set([...farms.filter((farm) => !drawn || have.includes(farm)), ...have.filter(isPlace)])];
}

/** The one of them they speak of: of those whose map shows the one asked for last, else the first; where none shows, the one asked for
 * last. The colours on the map are always its own. */
export function landInFocus(layers: readonly MapLayer[], all: Readonly<Record<string, string>>, asked: string | null): string | null {
  const lands = landsOn(layers);
  const seen = lands.filter((land) => landShown(layers, land, all));
  const among = seen.length > 0 ? seen : lands;
  return asked && among.includes(asked) ? asked : (among[0] ?? null);
}

/** Which map of this land to show to somebody who looked at `like` on another: the same one, or the first it has. */
export function kindLike(layers: readonly MapLayer[], photo: string, like: string | null): string | null {
  const there = layers.flatMap((layer) => (landLayer(layer)?.photo === photo ? [landLayer(layer)?.kind] : []));
  return (like && there.includes(like) ? like : LAND_KINDS.find((kind) => there.includes(kind))) ?? null;
}

/** What a piece of land is called on this map: "Whole farm", "Parcel 5854", "Kivumu cell". */
export function landCalled(photo: string, layers: readonly MapLayer[]): string {
  if (isPlace(photo)) {
    const [level, ...names] = photo.split(':');
    const own = names.at(-1) ?? '';
    return level === 'parcel' ? `Parcel ${own.split('/').at(-1)}` : `${own} ${level}`;
  }
  const farms = farmPhotos(layers);
  const farm = farms.find((one) => one.id === photo);
  if (farm) return farms.length > 1 ? farm.name : 'Whole farm';
  // its drone photo was taken off this map: "Plants (NDVI) - Murambi" still says whose it is
  return (
    layers
      .find((layer) => landLayer(layer)?.photo === photo)
      ?.name.split(' - ')
      .slice(1)
      .join(' - ') || 'Whole farm'
  );
}

/** What tells it from another of that name: a parcel's whole number, or where a place lies, the nearest first. */
export function landWithin(photo: string): string {
  if (!isPlace(photo)) return '';
  const [level, ...names] = photo.split(':');
  return level === 'parcel' ? names.join(':') : names.slice(0, -1).reverse().join(', ');
}

/** What a registered parcel's maps are known by (admin_boundaries.unit_code). */
export const parcelLand = (upi: string) => `parcel:${upi}`;

const PARTS = ['village', 'cell', 'sector', 'district'];

/** What stands before a question about a parcel or a place, for Sage to know which one: "Parcel 3/01/11/04/1554:", "Kivumu cell, Ruganda
 * sector, Karongi district:". */
export function landAbout(photo: string): string {
  const [level, ...names] = photo.split(':');
  if (level === 'parcel') return `Parcel ${names[0]}:`;
  const levels = PARTS.slice(PARTS.indexOf(level));
  return `${names
    .reverse()
    .map((name, i) => `${name} ${levels[i]}`)
    .join(', ')}:`;
}

/** How far along a range a value lies, 0 to 1, kept inside the range. */
export const shareAlong = (value: number, low: number, high: number) =>
  high > low ? Math.min(1, Math.max(0, (value - low) / (high - low))) : 0;

/** Where it lies: west, south, east, north. */
export function landBounds(layers: readonly MapLayer[], photo: string): [number, number, number, number] | null {
  const bounds = layers.find((layer) => (layer.id === photo || landLayer(layer)?.photo === photo) && layer.bounds?.length === 4)?.bounds;
  return (bounds as [number, number, number, number] | undefined) ?? null;
}

/** One field or parcel of a farm whose card is open, with its own figure on each map of that farm. */
export interface OwnLand extends LandFigures {
  name: string;
  photo: string;
}

interface LandFigures {
  on_map?: Record<string, string>;
  /** How far along each map's strip that lies, 0 to 1. */
  drawn?: Record<string, number>;
  outline?: string | null;
}

/** Its reading on this map, newest or on the day that is drawn; null where it has none of its own (too small, or a map of squares too
 * wide for one field): the farm's is then shown, and called the farm's. */
export function ownReading(
  own: OwnLand | null,
  photo: string | null,
  kind: string | null,
  day: { fields: Record<string, string>; at: Record<string, number> } | null,
): { figure: string; at: number } | null {
  if (!own || own.photo !== photo || !kind) return null;
  const figure = figureOn(own, kind, day?.fields ?? null);
  const at = day ? day.at[own.outline ?? ''] : own.drawn?.[kind];
  return figure && at !== undefined ? { figure, at } : null;
}

/** The kind of the land map a person sees on this photo now. */
export function landOnPhoto(layers: readonly MapLayer[], hidden: readonly string[], photo: string | null | undefined): string | null {
  const seen = layers.find((layer) => !hidden.includes(layer.id) && landLayer(layer)?.photo === photo);
  return (seen && landLayer(seen)?.kind) ?? null;
}

/** The drone photos these maps are made for: pictures with a place, not a file of one value a pixel. */
export const farmPhotos = (layers: readonly MapLayer[]) =>
  layers.filter((layer) => layer.type === 'raster' && layer.bounds?.length === 4 && !layer.metadata?.raster_value_stats_b1);

/** The layers of the ordinary list: all but the maps of the land, which have a list of their own (LandMaps). One whose photo is no
 * longer on the map stays, or nothing could switch it off or take it away. */
export function ordinaryLayers(layers: readonly MapLayer[]): MapLayer[] {
  const lands = new Set(landsOn(layers));
  return layers.filter((layer) => !lands.has(landLayer(layer)?.photo ?? ''));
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
