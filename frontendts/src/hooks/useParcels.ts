import { useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import type { Map as MLMap } from 'maplibre-gl';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useOutlines } from '@/hooks/useOutlines';
import { getJson, sendJson } from '@/lib/apiJson';
import { askAgain } from '@/lib/serverAway';
import { ServerError } from '@/lib/serverError';
import type { EphemeralAction } from '@/lib/types';

// The registered parcels of the land register (src/services/registered_parcels.py): the smallest level of places, below the
// village. A parcel is a piece of land with a number, not a field. They come a square of the map at a time, wherever in the country
// the reader has gone close enough. Where the server has them switched off it answers 404 and nothing shows.

/** What marks a parcel of farm land: apart from the white of fields and the yellow of borders, and quieter than both. */
export const PARCEL_COLOUR = '#cfe3bd';
/** From this zoom the parcels are drawn: about a hundred of them across, as with the levels above (lib/adminLevels.ts). */
export const PARCELS_FROM = 15.5;
export const PARCEL_NUMBERS_FROM = 17.3; // closer than this a parcel is wide enough for its number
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
  /** The view is wider than what is asked for: only the parcels around its middle are here. */
  cut: boolean;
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
  /** `called`: "Field 7" or "Plot 12"; `most`: this parcel has the most of it; `itself`: the parcel's own row, on a photo whose
   * answers go by the registered parcels. */
  fields: { called: string; name: string; part: string | null; most: boolean; itself?: boolean }[];
}

const A_DAY = 24 * 60 * 60_000; // the register changes slowly, and the server reads it again by itself
const ASK_AGAIN_MS = 60_000; // the server leaves a land register that failed alone for as long
// A refusal (404: no parcels here) is final. A land register that is away is asked again until it answers, by itself.
const refused = (error: Error | null) => error instanceof ServerError && error.status >= 400 && error.status < 500;
const once = {
  staleTime: A_DAY,
  retry: (failed: number, error: Error) => !refused(error) && askAgain(failed, error),
  refetchInterval: ({ state }: { state: { status: string; error: Error | null } }) =>
    state.status === 'error' && !refused(state.error) && ASK_AGAIN_MS,
} as const;

/** What the server says of its registered parcels; undefined where it has none, and on a map that is not a farm's. */
function useAboutParcels(farm: boolean): { squares_a_degree: number } | undefined {
  const { data } = useQuery({
    queryKey: ['parcels-about'],
    queryFn: () => getJson<{ squares_a_degree: number }>('/api/rwanda/parcels'),
    enabled: farm,
    ...once,
  });
  return farm ? data : undefined;
}

const NONE: string[] = [];

/** The squares of the map in view, the nearest to its middle first: they are read in that order. `cut`: there are more. */
function squaresInView(map: MLMap, aDegree: number): { squares: string[]; cut: boolean } {
  const [view, middle] = [map.getBounds(), map.getCenter()];
  const at = (v: number) => Math.floor(v * aDegree);
  const found: { name: string; far: number }[] = [];
  for (let x = at(view.getWest()); x <= at(view.getEast()); x++)
    for (let y = at(view.getSouth()); y <= at(view.getNorth()); y++)
      found.push({ name: `${x}/${y}`, far: Math.hypot(x + 0.5 - middle.lng * aDegree, y + 0.5 - middle.lat * aDegree) });
  const near = found.sort((a, b) => a.far - b.far).slice(0, MOST_SQUARES);
  return { squares: near.map(({ name }) => name), cut: found.length > near.length };
}
const sameSquares = (a: string[], b: string[]) => a.length === b.length && a.every((name) => b.includes(name));

/** The registered parcels where the map is, while `on`. */
export function useParcelsInView(map: MLMap | null, farm: boolean, on: boolean): ParcelsInView {
  const about = useAboutParcels(farm);
  const aDegree = about?.squares_a_degree;
  const [view, setView] = useState<{ close: boolean; squares: string[]; cut: boolean }>({ close: false, squares: NONE, cut: false });
  useEffect(() => {
    if (!map || !aDegree) return;
    const look = () => {
      const close = map.getZoom() >= PARCELS_FROM;
      const { squares, cut } = close ? squaresInView(map, aDegree) : { squares: NONE, cut: false };
      setView((was) => (was.close === close && was.cut === cut && sameSquares(was.squares, squares) ? was : { close, squares, cut }));
    };
    look();
    map.on('moveend', look);
    return () => {
      map.off('moveend', look);
    };
  }, [map, aDegree]);
  const combine = useCallback(
    (all: { data?: ParcelMap; isPending: boolean; isError: boolean }[]) => ({
      maps: new Set(all.flatMap(({ data }) => (data ? [data] : []))), // a list would be compared corner by corner with the last one
      reading: all.some((square) => square.isPending),
      away: all.some((square) => square.isError && !square.data),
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
  return { there: !!about, close: view.close, parcels, reading, away, cut: on && view.cut };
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

const FIELDS_OF = 'parcel-fields';

/** The parcels that the fields of these photos lie on, by photo, as they were last told. Asked again when a field is drawn, moved,
 * named or removed (landChanged): meanwhile (`asking`), and when that failed (`away`), what was told before may lack a field. */
export function useLandWithFields(photos: string[], there: boolean) {
  const combine = useCallback(
    (all: { data?: { photo: string; parcels: LandWithFields[] }; isError: boolean; isFetching: boolean; isPending: boolean }[]) => ({
      known: new Map(all.flatMap(({ data }) => (data ? [[data.photo, data.parcels] as const] : []))),
      asking: all.some(({ isFetching, isPending }) => isFetching || isPending),
      away: all.some(({ isError }) => isError),
    }),
    [],
  );
  return useQueries({
    queries: photos.map((photo) => ({
      queryKey: [FIELDS_OF, photo],
      queryFn: async () => ({ photo, ...(await getJson<{ parcels: LandWithFields[] }>(`/api/layer/${photo}/parcels/fields`)) }),
      enabled: there,
      ...once,
    })),
    combine,
  });
}

/** Asks again which parcels the fields of a photo lie on: a list has one that the answer did not know. */
export function useAskForFieldsAgain() {
  const client = useQueryClient();
  return useCallback((photo: string) => void client.invalidateQueries({ queryKey: [FIELDS_OF, photo] }), [client]);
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
  const there = !!useAboutParcels(!!photoId && !!outline);
  const on = useQuery({
    queryKey: ['field-parcels', photoId, outline],
    queryFn: () => sendJson<FieldParcels>(`/api/layer/${photoId}/field-parcels`, 'POST', outline),
    enabled: there,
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
