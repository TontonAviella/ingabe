import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { getJson, sendJson } from '@/lib/apiJson';
import { isPlace, landLayer, reasonAlone, shortName } from '@/lib/landMaps';
import { useMayEdit } from '@/lib/mayEdit';
import { askWhileAway } from '@/lib/serverAway';
import type { ServerError } from '@/lib/serverError';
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

/** The maps of this photo's land as the list last heard them, asking for nothing itself. */
export function useLandRows(photo: string | null | undefined): LandMapRow[] | undefined {
  return useQuery<{ maps: LandMapRow[] }>({ queryKey: [LANDS, photo], queryFn: skipToken }).data?.maps;
}

/** Why a parcel or a place can have no map at all, as the server told its list: too narrow for the satellite. */
export function useNoMaps(photo: string | null | undefined): string | null {
  const { error } = useQuery<{ maps: LandMapRow[] }, ServerError>({ queryKey: [LANDS, photo], queryFn: skipToken });
  return error?.status === 422 ? reasonAlone(error.message) : null;
}

/** Puts a map of a piece of land on the map: of a photo or a place that is there, by one of its layers, or of a place that has none yet. */
export function usePutLandMap({ map, land, onAdded }: Lands, photo: string) {
  const client = useQueryClient();
  return useMutation<{ layer_id: string; kind: string }, ServerError, { key: string; layer_id?: string; place?: string }, () => boolean>({
    mutationFn: (body) => sendJson(`/api/maps/${map.map_id}/land-maps`, 'POST', body),
    onMutate: land.waiting,
    onSuccess: async ({ kind }, _, stillWanted) => {
      // it shows once the map has it: until then the one before stays. Who opened another parcel meanwhile is not taken back to this one
      if (stillWanted()) land.show(photo, kind);
      onAdded();
      await Promise.all([
        client.invalidateQueries({ queryKey: ['mapStyle', map.map_id] }), // its drawing, which the map asks for apart
        client.invalidateQueries({ queryKey: [LANDS, photo] }), // read anew while it was put on, its figure can have changed
      ]);
    },
  });
}

export interface Lands {
  map: MapData;
  land: LandChoice;
  onAdded: () => void;
}

/** `photo`: the land they are of (landLayer). `layerId`: the layer it is asked for by, the drone photo itself or a place's own map; null:
 * of a place that has no map here yet, asked for by its name. `none`: why it can have none; nothing is then asked for. */
export function useLandMaps({ map, land, onAdded }: Lands, photo: string, layerId: string | null, none: string | null = null) {
  const mayEdit = useMayEdit();
  const [asked, setAsked] = useState<string | null>(null);
  const list = useQuery<{ maps: LandMapRow[] }, ServerError>({
    queryKey: [LANDS, photo],
    queryFn: () =>
      getJson(layerId ? `/api/layer/${layerId}/land-maps` : `/api/maps/${map.map_id}/land-maps?place=${encodeURIComponent(photo)}`),
    enabled: !none,
    refetchInterval: (query) =>
      query.state.data?.maps.some((row) => row.making) ? (isPlace(photo) ? ASK_PLACE_AGAIN_MS : ASK_AGAIN_MS) : false,
    retry: askWhileAway, // a photo that is no farm's has none (404)
  });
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
    none: none ?? (list.isError && ![401, 403, 404].includes(list.error.status) ? reasonAlone(list.error.message) : null),
    /** This one is being put on the map. */
    busy: (row: LandMapRow) => put.isPending && asked === row.key,
    waiting: put.isPending,
    problem: put.isError ? reasonAlone(put.error.message) : null,
    show: (row: LandMapRow) => {
      if (there.has(row.kind)) return land.show(photo, row.kind);
      setAsked(row.key);
      put.mutate(layerId ? { layer_id: layerId, key: row.key } : { place: photo, key: row.key });
    },
    hide: () => land.show(photo, null),
  };
}
