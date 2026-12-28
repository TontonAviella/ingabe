import { useQueries, useQuery } from '@tanstack/react-query';
import type { Map as MLMap } from 'maplibre-gl';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useOutlines } from '@/hooks/useOutlines';
import { getJson, sendJson } from '@/lib/apiJson';
import { ServerError } from '@/lib/serverError';
import type { EphemeralAction } from '@/lib/types';

// The registered parcels of the land register (src/services/registered_parcels.py): the smallest level of places, below the
// village. A parcel is a piece of land with a number, not a field. They come a square of the map at a time, wherever in the country
// the reader has gone close enough. Where the server has them switched off it answers 404 and nothing shows.

/** What marks a parcel of farm land: apart from the white of fields and the yellow of borders, and quieter than both. */
export const PARCEL_COLOUR = '#cfe3bd';
/** From this zoom the parcels are drawn: about a hundred of them across, as with the levels above (lib/adminLevels.ts). */
export const PARCELS_FROM = 15.5;
const MOST_SQUARES = 16; // of one view: a map tilted for the hills sees as far as the horizon

type Land = GeoJSON.Polygon | GeoJSON.MultiPolygon;

export interface Parcel {
  /** Its number in the land register, whole: "3/01/11/04/1554". */
  upi: string;
  /** The last part of it, which tells neighbours apart: "1554". */
  number: string;
  /** Its registered size in words; null when the register has none. */
  size: string | null;
  /** Where on it its number is written. */
  at: [lon: number, lat: number];
}

export interface ParcelFacts extends Parcel {
  village: string | null;
  cell: string | null;
  sector: string | null;
  district: string | null;
  /** What the land use plan has it for ("Agriculture zone"), and whether that is farm land; null where the map does not say. */
  use: string | null;
  farm: boolean | null;
  area_m2: number | null;
}

export type ParcelFeature = GeoJSON.Feature<Land, ParcelFacts>;

type ParcelMap = GeoJSON.FeatureCollection<Land, ParcelFacts> & {
  read_on: string;
  source: string;
  /** How far its lines and a drone photo may lie apart. */
  lines_m: number;
};

/** One parcel, with the day its square was read and whose map it is from. */
export interface OpenParcel extends Pick<ParcelMap, 'read_on' | 'source' | 'lines_m'> {
  parcel: ParcelFeature;
}

/** The parcels in view. */
export interface ParcelsInView {
  /** Whether this server has registered parcels at all. */
  there: boolean;
  /** Whether the map is close enough for them. */
  close: boolean;
  parcels: OpenParcel[];
  /** Part of the view is still being read, or could not be. */
  reading: boolean;
  away: boolean;
}

export interface FieldParcels {
  /** The parcels the field lies on, the one with most of it first; `part`: how much of the field, in words. */
  parcels: (Parcel & { part: string; geometry: Land })[];
  /** What the field's card says: a parcel's number, or on how many it lies; null when it lies on none. */
  said: string | null;
  note: string | null;
}

/** A parcel with the fields of a photo that lie on it; without a number: the fields on no parcel. */
export interface LandWithFields {
  upi: string | null;
  number: string | null;
  size: string | null;
  /** How much of it its fields cover. */
  covered: string | null;
  /** `called`: "Field 7" or "Plot 12"; `most`: this parcel has the most of it. */
  fields: { called: string; name: string; part: string | null; most: boolean }[];
}

const A_DAY = 24 * 60 * 60_000; // the register changes slowly, and the server reads it again by itself
// The land register can be away for a moment, and comes back by itself; a refusal (404: no parcels here) is final.
const again = (failed: number, error: Error) => failed < 3 && !(error instanceof ServerError && error.status < 500);
const once = { staleTime: A_DAY, retry: again } as const;

const NONE: string[] = [];

/** The squares of the map in view, the nearest to its middle first. */
function squaresInView(map: MLMap, aDegree: number): string[] {
  const [view, middle] = [map.getBounds(), map.getCenter()];
  const at = (v: number) => Math.floor(v * aDegree);
  const found: { name: string; far: number }[] = [];
  for (let x = at(view.getWest()); x <= at(view.getEast()); x++)
    for (let y = at(view.getSouth()); y <= at(view.getNorth()); y++)
      found.push({ name: `${x}/${y}`, far: Math.hypot(x + 0.5 - middle.lng * aDegree, y + 0.5 - middle.lat * aDegree) });
  return found
    .sort((a, b) => a.far - b.far)
    .slice(0, MOST_SQUARES)
    .map(({ name }) => name);
}

/** The registered parcels where the map is, while `on`. */
export function useParcelsInView(map: MLMap | null, farm: boolean, on: boolean): ParcelsInView {
  const about = useQuery({
    queryKey: ['parcels-about'],
    queryFn: () => getJson<{ squares_a_degree: number }>('/api/rwanda/parcels'),
    enabled: farm,
    ...once,
  }).data;
  const aDegree = about?.squares_a_degree;
  const [view, setView] = useState<{ close: boolean; squares: string[] }>({ close: false, squares: NONE });
  useEffect(() => {
    if (!map || !aDegree) return;
    const look = () => {
      const close = map.getZoom() >= PARCELS_FROM;
      const squares = close ? squaresInView(map, aDegree) : NONE;
      setView((was) => (was.close === close && was.squares.join() === squares.join() ? was : { close, squares }));
    };
    look();
    map.on('moveend', look);
    return () => {
      map.off('moveend', look);
    };
  }, [map, aDegree]);
  const combine = useCallback(
    (all: { data?: ParcelMap; isPending: boolean; isError: boolean }[]) => ({
      maps: all.flatMap(({ data }) => (data ? [data] : [])),
      reading: all.some((square) => square.isPending),
      away: all.some((square) => square.isError),
    }),
    [],
  );
  const squares = on ? view.squares : NONE;
  const { maps, reading, away } = useQueries({
    queries: squares.map((name) => ({
      queryKey: ['parcels', name],
      queryFn: () => getJson<ParcelMap>(`/api/rwanda/parcels/${name}`),
      ...once,
    })),
    combine,
  });
  const parcels = useMemo(() => {
    const once = new Map<string, OpenParcel>(); // one that lies across the side of a square is in both
    for (const { features, read_on, source, lines_m } of maps)
      for (const parcel of features) once.set(parcel.properties.upi, { parcel, read_on, source, lines_m });
    return [...once.values()];
  }, [maps]);
  return { there: !!about, close: view.close, parcels, reading, away };
}

/** The one parcel with this number, wherever it lies; rejects with the server's plain line. */
export async function parcelByNumber(upi: string): Promise<OpenParcel> {
  const { features, read_on, source, lines_m } = await getJson<ParcelMap>(`/api/rwanda/parcels/by-number?upi=${encodeURIComponent(upi)}`);
  return { parcel: features[0], read_on, source, lines_m };
}

/** Opens the parcel that Sage shows (src/tools/registered_parcel.py), once for each time she does. */
export function useParcelFromSage(actions: EphemeralAction[], onOpen: (parcel: OpenParcel) => void) {
  const shown = actions.find(({ status, updates }) => status === 'active' && updates?.show_parcel);
  const [id, upi] = [shown?.action_id, shown?.updates.show_parcel];
  const open = useRef(onOpen);
  open.current = onOpen;
  // biome-ignore lint/correctness/useExhaustiveDependencies: asked for the same parcel again, she opens it again
  useEffect(() => {
    if (upi) parcelByNumber(upi).then(open.current, () => undefined); // her answer says why, when it cannot be read
  }, [id, upi]);
}

/** The parcels that a photo's fields lie on, each with its fields; undefined until that is known. Asked again when a field is
 * drawn, moved, named or removed (landChanged). */
export function useLandWithFields(photoId: string | null | undefined, there: boolean): LandWithFields[] | undefined {
  return useQuery({
    queryKey: ['parcel-fields', photoId],
    queryFn: () => getJson<{ parcels: LandWithFields[] }>(`/api/layer/${photoId}/parcels/fields`),
    enabled: there && !!photoId,
    ...once,
  }).data?.parcels;
}

/** The parcels one open field lies on, with their lines drawn around it under `name`: each panel its own, since both are on the
 * screen at once and one with nothing open would wipe the other's. `drawn`: off while the field's own line is moved. */
export function useFieldParcels(
  map: MLMap | null,
  name: string,
  photoId: string | undefined,
  outline: GeoJSON.Geometry | undefined,
  drawn: boolean,
) {
  const on = useQuery({
    queryKey: ['field-parcels', photoId, outline],
    queryFn: () => sendJson<FieldParcels>(`/api/layer/${photoId}/field-parcels`, 'POST', outline),
    enabled: !!photoId && !!outline,
    ...once, // the card is whole without it
  }).data;
  const lines = useMemo<GeoJSON.FeatureCollection | null>(
    () =>
      drawn && on?.parcels.length
        ? {
            type: 'FeatureCollection',
            features: on.parcels.flatMap(({ upi, number, at, geometry }): GeoJSON.Feature[] => [
              { type: 'Feature', geometry, properties: { upi, colour: PARCEL_COLOUR, width: 2, fill: 0 } },
              {
                type: 'Feature',
                geometry: { type: 'Point', coordinates: at },
                properties: { kind: 'label', label: number, colour: PARCEL_COLOUR },
              },
            ]),
          }
        : null,
    [drawn, on],
  );
  useOutlines(map, name, lines);
  return on;
}
