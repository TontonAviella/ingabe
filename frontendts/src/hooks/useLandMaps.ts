import { queryOptions, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { getJson, sendJson } from '@/lib/apiJson';
import { isPlace, landLayer, reasonAlone, shortName } from '@/lib/landMaps';
import { useMayEdit } from '@/lib/mayEdit';
import { askWhileAway, eachMinuteUntilThere } from '@/lib/serverAway';
import { inWords, type ServerError } from '@/lib/serverError';
import type { MapData } from '@/lib/types';

// The maps one piece of land has (land_maps.listed): what each says here, and showing one at a tap. The list under Layers and the
// buttons in the map's key are both made of this, so they never say different things.

export interface LandMapRow {
  key: string;
  kind: string;
  name: string;
  /** What it shows here, or would show. */
  says: string;
  ready: boolean;
  colours: string[];
  /** The land's own reading, as the map's key says it: two words, the figure, the day, and how far along the colours it lies (0 to 1). */
  word?: string;
  figure?: string;
  when?: string;
  at?: number;
  /** Said where a parcel is so small that its neighbours' land is in the figure too. */
  mixed?: string;
  /** Being read from the satellites now: minutes, for a photo that is new. */
  making?: boolean;
  /** Why there is none. */
  cannot?: string;
}

const ASK_AGAIN_MS = 5_000;
const ASK_PLACE_AGAIN_MS = 2_000; // a parcel takes seconds to read, a farm's whole year minutes
const LANDS = 'land-maps';

type OnMap = Pick<MapData, 'map_id' | 'layers'>;

/** The layer a land's maps are asked for by: a farm's drone photo, or a layer of a parcel or a place; undefined where that has none on this
 * map, and is asked for by its name. */
const askedBy = ({ layers }: OnMap, photo: string) =>
  isPlace(photo) ? layers.find((layer) => landLayer(layer)?.photo === photo)?.id : photo;

/** The list of this land's maps as the server gives it. Everybody who reads it takes it from here: the query goes by what its last reader gave it, and one
 * that could only look left the list unable to ask again (2027-01-02: "Missing queryFn" stood on the screen). */
function listOf(map: OnMap, photo: string) {
  const layerId = askedBy(map, photo);
  return queryOptions<{ maps: LandMapRow[] }, ServerError>({
    queryKey: [LANDS, photo],
    queryFn: () =>
      getJson(layerId ? `/api/layer/${layerId}/land-maps` : `/api/maps/${map.map_id}/land-maps?place=${encodeURIComponent(photo)}`),
    refetchInterval: (query) =>
      query.state.data?.maps.some((row) => row.making) ? (isPlace(photo) ? ASK_PLACE_AGAIN_MS : ASK_AGAIN_MS) : eachMinuteUntilThere(query),
    retry: askWhileAway, // why there is none is said at once, and the maps that are there can be switched meanwhile
  });
}

const NO_MAP: OnMap = { map_id: '', layers: [] }; // a farm's list goes by its photo alone

/** The maps of a farm, by its drone photo, as the list last heard them, asking for nothing itself. */
export function useLandRows(photo: string | null | undefined): LandMapRow[] | undefined {
  return useQuery({ ...listOf(NO_MAP, photo ?? ''), enabled: false }).data?.maps;
}

/** Why a parcel or a place can have no map at all, as the server told its list: too narrow for the satellite. */
export function useNoMaps(map: OnMap, photo: string | null | undefined): string | null {
  const { error } = useQuery({ ...listOf(map, photo ?? ''), enabled: false });
  return error?.status === 422 ? reasonAlone(error.message) : null;
}

/** Puts a map of a piece of land on the map: of a photo or a place that is there, by one of its layers, or of a place that has none yet. */
export function usePutLandMap({ map, land, onAdded }: Lands, photo: string) {
  const client = useQueryClient();
  const put = useMutation<{ layer_id: string; kind: string }, ServerError, { of: string; key: string }, () => boolean>({
    mutationFn: ({ of, key }) => {
      const own = askedBy(map, of);
      return sendJson(`/api/maps/${map.map_id}/land-maps`, 'POST', own ? { layer_id: own, key } : { place: of, key });
    },
    onMutate: land.waiting,
    onSuccess: async ({ kind }, { of }, stillWanted) => {
      // it shows once the map has it: until then the one before stays. Who opened another parcel meanwhile is not taken back to this one
      if (stillWanted()) land.show(of, kind);
      onAdded();
      await Promise.all([
        client.invalidateQueries({ queryKey: ['mapStyle', map.map_id] }), // its drawing, which the map asks for apart
        client.invalidateQueries({ queryKey: [LANDS, of] }), // read anew while it was put on, its figure can have changed
      ]);
    },
  });
  const mine = put.variables?.of === photo; // the key and the list turn to other land, and say nothing there of a map of the one before
  return {
    put: (key: string) => put.mutate({ of: photo, key }),
    /** The one that is being put on the map now. */
    busy: mine && put.isPending ? put.variables.key : null,
    problem: mine && put.isError ? reasonAlone(inWords(put.error)) : null,
  };
}

export interface Lands {
  map: MapData;
  land: LandChoice;
  onAdded: () => void;
}

/** `photo`: the land they are of (landLayer). `none`: why it can have none; nothing is then asked for. */
export function useLandMaps({ map, land, onAdded }: Lands, photo: string, none: string | null = null) {
  const mayEdit = useMayEdit();
  const list = useQuery({ ...listOf(map, photo), enabled: !none });
  const put = usePutLandMap({ map, land, onAdded }, photo);
  const onMap = map.layers.flatMap((layer) => {
    const one = landLayer(layer);
    return one?.photo === photo ? [{ kind: one.kind, name: shortName(layer) ?? layer.name }] : [];
  });
  const there = new Set(onMap.map((one) => one.kind));
  // when the list cannot be had, those on the map can still be switched and put away
  const known: LandMapRow[] =
    list.data?.maps ?? (list.isError ? onMap.map((one) => ({ ...one, key: one.kind, says: '', ready: true, colours: [] })) : []);
  return {
    // who may only look sees the maps someone put on
    rows: known.filter((row) => mayEdit || there.has(row.kind)),
    shown: land.shown(photo),
    /** It is there, with its reading. */
    can: (row: LandMapRow) => there.has(row.kind) || row.ready,
    /** A tap shows it: what is not read yet of a place is read then. */
    offers: (row: LandMapRow) => there.has(row.kind) || row.ready || (isPlace(photo) && !row.cannot),
    /** Nothing is known of it yet. */
    asking: list.isPending && !none,
    /** Why there is none: too small for the satellite, or the satellites cannot be asked just now. */
    none: none ?? (list.isError && ![401, 403, 404].includes(list.error.status) ? reasonAlone(inWords(list.error)) : null),
    /** This one is being put on the map. */
    busy: (row: LandMapRow) => put.busy === row.key,
    waiting: put.busy !== null,
    problem: put.problem,
    show: (row: LandMapRow) => (there.has(row.kind) ? land.show(photo, row.kind) : put.put(row.key)),
    hide: () => land.show(photo, null),
  };
}
