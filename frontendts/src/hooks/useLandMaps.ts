import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { getJson, sendJson } from '@/lib/apiJson';
import { landLayer } from '@/lib/landMaps';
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
  /** Being read from the satellites now: minutes, for a photo that is new. */
  making?: boolean;
  /** Why there is none. */
  cannot?: string;
}

const ASK_AGAIN_MS = 5_000;
const LANDS = 'land-maps';

/** The maps of this photo's land as the list last heard them, asking for nothing itself. */
export function useLandRows(photo: string | null | undefined): LandMapRow[] | undefined {
  return useQuery<{ maps: LandMapRow[] }>({ queryKey: [LANDS, photo], queryFn: skipToken }).data?.maps;
}

export interface Lands {
  map: MapData;
  land: LandChoice;
  onAdded: () => void;
}

/** `photo`: the land they are of (landLayer). `layerId`: the layer it is asked for by, the drone photo itself or a place's own map. */
export function useLandMaps({ map, land, onAdded }: Lands, photo: string, layerId: string) {
  const mayEdit = useMayEdit();
  const client = useQueryClient();
  const [asked, setAsked] = useState<string | null>(null);
  const list = useQuery({
    queryKey: [LANDS, photo],
    queryFn: () => getJson<{ maps: LandMapRow[] }>(`/api/layer/${layerId}/land-maps`),
    refetchInterval: (query) => (query.state.data?.maps.some((row) => row.making) ? ASK_AGAIN_MS : false),
    retry: askWhileAway, // a photo that is no farm's has none (404)
  });
  const put = useMutation<{ layer_id: string; kind: string }, ServerError, string>({
    mutationFn: (key) => sendJson(`/api/maps/${map.map_id}/land-maps`, 'POST', { layer_id: layerId, key }),
    onSuccess: async ({ kind }) => {
      land.show(photo, kind); // it shows once the map has it: until then the one before stays
      onAdded();
      await Promise.all([
        client.invalidateQueries({ queryKey: ['mapStyle', map.map_id] }), // its drawing, which the map asks for apart
        client.invalidateQueries({ queryKey: [LANDS, photo] }), // read anew while it was put on, its figure can have changed
      ]);
    },
  });
  const onMap = map.layers.flatMap((layer) => {
    const one = landLayer(layer);
    return one?.photo === photo ? [{ kind: one.kind, name: layer.name }] : [];
  });
  const there = new Set(onMap.map((one) => one.kind));
  // when the list cannot be had, those on the map can still be switched and put away: "Plants (NDVI) - Murambi" is "Plants (NDVI)"
  const known: LandMapRow[] =
    list.data?.maps ??
    (list.isError
      ? onMap.map((one) => ({ ...one, key: one.kind, name: one.name.split(' - ')[0], says: '', ready: true, colours: [] }))
      : []);
  return {
    // who may only look sees the maps someone put on
    rows: known.filter((row) => mayEdit || there.has(row.kind)),
    shown: land.shown(photo),
    can: (row: LandMapRow) => there.has(row.kind) || row.ready,
    /** This one is being put on the map. */
    busy: (row: LandMapRow) => put.isPending && asked === row.key,
    waiting: put.isPending,
    problem: put.isError ? put.error.message : null,
    show: (row: LandMapRow) => {
      if (there.has(row.kind)) return land.show(photo, row.kind);
      setAsked(row.key);
      put.mutate(row.key);
    },
    hide: () => land.show(photo, null),
  };
}
