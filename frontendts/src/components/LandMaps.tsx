import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { useState } from 'react';
import { Trouble } from '@/components/Trouble';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { getJson, sendJson } from '@/lib/apiJson';
import { farmPhotos, landLayer } from '@/lib/landMaps';
import { useMayEdit } from '@/lib/mayEdit';
import type { ServerError } from '@/lib/serverError';
import type { MapData, MapLayer } from '@/lib/types';

interface LandMapRow {
  key: string;
  kind: string;
  name: string;
  /** What it shows here, or would show. */
  says: string;
  ready: boolean;
  colours: string[];
  /** Being read from the satellites now: minutes, for a photo that is new. */
  making?: boolean;
  /** Why there is none. */
  cannot?: string;
}

const ASK_AGAIN_MS = 5_000;

/** What the satellites say of the land on a drone photo, as maps that take one another's place: a tap shows one, a tap on
 * the one that shows puts it away. */
export function LandMaps({ map, land, onAdded }: { map: MapData; land: LandChoice; onAdded: () => void }) {
  const photos = farmPhotos(map.layers);
  return photos.map((photo) => (
    <PhotoLand key={photo.id} map={map} photo={photo} named={photos.length > 1} land={land} onAdded={onAdded} />
  ));
}

function PhotoLand({
  map,
  photo,
  named,
  land,
  onAdded,
}: {
  map: MapData;
  photo: MapLayer;
  named: boolean;
  land: LandChoice;
  onAdded: () => void;
}) {
  const mayEdit = useMayEdit();
  const client = useQueryClient();
  const [asked, setAsked] = useState<string | null>(null);
  const list = useQuery({
    queryKey: ['land-maps', photo.id],
    queryFn: () => getJson<{ maps: LandMapRow[] }>(`/api/layer/${photo.id}/land-maps`),
    refetchInterval: (query) => (query.state.data?.maps.some((row) => row.making) ? ASK_AGAIN_MS : false),
    retry: false, // a photo that is no farm's has none (404)
  });
  const put = useMutation<{ layer_id: string; kind: string }, ServerError, string>({
    mutationFn: (key) => sendJson(`/api/maps/${map.map_id}/land-maps`, 'POST', { layer_id: photo.id, key }),
    onSuccess: async ({ kind }) => {
      land.show(photo.id, kind); // it shows once the map has it: until then the one before stays
      onAdded();
      await client.invalidateQueries({ queryKey: ['mapStyle', map.map_id] }); // its drawing, which the map asks for apart
    },
  });
  const onMap = map.layers.flatMap((layer) => {
    const one = landLayer(layer);
    return one?.photo === photo.id ? [{ kind: one.kind, name: layer.name }] : [];
  });
  const there = new Set(onMap.map((one) => one.kind));
  // when the list cannot be had, those on the map can still be switched and put away: "Plants (NDVI) - Murambi" is "Plants (NDVI)"
  const known: LandMapRow[] =
    list.data?.maps ??
    (list.isError
      ? onMap.map((one) => ({ ...one, key: one.kind, name: one.name.split(' - ')[0], says: '', ready: true, colours: [] }))
      : []);
  // who may only look sees the maps someone put on
  const rows = known.filter((row) => mayEdit || there.has(row.kind));
  if (rows.length === 0) return null;
  const shown = land.shown(photo.id);
  const title = named ? `The land on ${photo.name}` : 'The land, from the satellite';
  return (
    <section aria-label={title} className="flex flex-col border-t border-line pt-3">
      <h3 className="m-0 px-2 pb-1 text-[12px] font-semibold text-fg-muted">{title}</h3>
      {rows.map((row) => {
        const on = shown === row.kind;
        const can = there.has(row.kind) || row.ready;
        const busy = put.isPending && asked === row.key;
        // its sentence is of the newest day: not said beside a map of another one
        const says = on && land.drawn(photo.id) ? 'An earlier date is on the map' : row.says;
        return (
          <button
            key={row.key}
            type="button"
            aria-pressed={on}
            disabled={!can || put.isPending}
            onClick={() => {
              if (there.has(row.kind)) return land.show(photo.id, on ? null : row.kind);
              setAsked(row.key);
              put.mutate(row.key);
            }}
            className={`flex min-h-11 w-full items-start gap-2.5 rounded-[10px] px-2 py-2 text-left enabled:cursor-pointer enabled:hover:bg-white/[0.06] ${on ? 'bg-white/[0.08]' : ''}`}
          >
            <span
              aria-hidden="true"
              className={`mt-0.5 flex size-5 shrink-0 flex-col overflow-hidden rounded-[6px] ${can ? '' : 'opacity-40'} ${on ? 'ring-2 ring-caramel ring-offset-2 ring-offset-panel' : ''}`}
            >
              {row.colours.map((colour) => (
                <span key={colour} className="flex-1" style={{ backgroundColor: colour }} />
              ))}
            </span>
            <span className="min-w-0 flex-1">
              <span className={`block text-[14px] leading-snug ${can ? 'text-fg' : 'text-fg-muted'} ${on ? 'font-semibold' : ''}`}>
                {row.name}
              </span>
              <span className="block text-[12px] leading-snug text-fg-muted">
                {row.cannot ?? (row.making && !can ? 'Being read from the satellite: a few minutes the first time' : says)}
              </span>
            </span>
            {(busy || (row.making && !can)) && <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin text-fg-muted" aria-hidden="true" />}
          </button>
        );
      })}
      {put.isError && <Trouble>{put.error.message}</Trouble>}
    </section>
  );
}
