import { useQuery } from '@tanstack/react-query';
import type { AddLayerObject, GeoJSONSource, Map as MLMap } from 'maplibre-gl';
import { useEffect, useState } from 'react';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { getJson } from '@/lib/apiJson';
import { landDaysUrl, landLayer, shareAlong } from '@/lib/landMaps';
import { newSinceLastVisit } from '@/lib/lastSeen';
import { askWhileAway } from '@/lib/serverAway';
import type { ServerError } from '@/lib/serverError';
import type { MapLayer } from '@/lib/types';

// A map of the land on a day a person chooses (src/services/land_days.py): drawn from its own data over the photo, on this
// screen alone, in place of the layer that is on the map for everyone.

/** land_days.SOURCE */
export const LAND_ON_A_DAY = 'land-on-a-day';
const LONG = 60 * 60_000; // a day long gone reads the same all day
const ASK_AGAIN_MS = 20_000; // while more days of a place are looked at

interface LandDays {
  /** The day the map itself is of, in words. */
  newest: string | null;
  newest_day?: string | null;
  quick: { says: string; day: string; when: string }[];
  /** Newest first. */
  days: { day: string; when: string }[];
  /** What is left out, and what a day means on this map. */
  note: string;
  /** Each one is a whole month: a district is never seen on one day. */
  months?: boolean;
  /** More of them come: the satellite's earlier days are still looked at. */
  reading?: boolean;
}

interface DayPicture {
  day: string;
  geojson: GeoJSON.FeatureCollection;
  layers: AddLayerObject[];
  /** What the map's key says of that day, as MapLegends draws it. */
  legend?: { word?: string; value?: string; when?: string; scale?: { low: number; high: number; mark?: { at: number } } };
  /** A field's figure on that day, by what its outline is known by (FieldFacts.outline), and how far along the strip that lies. */
  fields: Record<string, string>;
  fields_at?: Record<string, number>;
}

export interface LandDay {
  /** The layer whose map of the land shows, and its photo: the figures are of this photo's fields alone. */
  layerId: string;
  photo: string;
  kind: string;
  /** What there is to choose from; undefined until it is known. */
  days: LandDays | undefined;
  /** The day drawn now; null: the map's own, the newest. */
  day: string | null;
  /** What the land reads on that day. */
  said?: { word?: string; figure?: string; when?: string; at: number | null } | null;
  choose: (day: string | null) => void;
  /** Its newest picture is newer than the one this person saw when they were last here. */
  isNew: boolean;
  reading: boolean;
  problem: string | null;
  /** The figures of the fields on that day; null: their newest ones hold. `fieldsAt`: where each lies along the strip. */
  fields: Record<string, string> | null;
  fieldsAt?: Record<string, number>;
}

function draw(map: MLMap, picture: DayPicture | null, over: string) {
  const old = (map.getStyle()?.layers ?? []).filter((layer) => 'source' in layer && layer.source === LAND_ON_A_DAY);
  for (const layer of old) map.removeLayer(layer.id);
  if (!picture) {
    if (map.getSource(LAND_ON_A_DAY)) map.removeSource(LAND_ON_A_DAY);
    return;
  }
  const source = map.getSource(LAND_ON_A_DAY) as GeoJSONSource | undefined;
  if (source) source.setData(picture.geojson);
  else map.addSource(LAND_ON_A_DAY, { type: 'geojson', data: picture.geojson });
  // where the map's own layer lies: over the photo, under the lines and names of the fields
  const place = (map.getStyle()?.layers ?? []).find((layer) => 'source' in layer && layer.source === over)?.id;
  for (const layer of picture.layers) map.addLayer(layer, place);
}

const saidOn = ({ word, value, when, scale }: NonNullable<DayPicture['legend']>) => ({
  word,
  figure: value,
  when,
  at: scale?.mark ? shareAlong(scale.mark.at, scale.low, scale.high) : null,
});

/** The day of the map of the land that shows, and its drawing. null when none shows. */
export function useLandDay(map: MLMap | null, layers: readonly MapLayer[], hidden: readonly string[], land: LandChoice): LandDay | null {
  // the land that is spoken of: of several that show (two farms side by side) the key's dates and tabs are this one's
  const layer = layers.find((one) => !hidden.includes(one.id) && land.focus !== null && landLayer(one)?.photo === land.focus);
  const of = layer ? landLayer(layer) : null;
  const layerId = layer?.id ?? null;
  const chosen = of ? land.day(of.photo) : null;
  const base = layer && of && landDaysUrl(layer.id, of);
  const days = useQuery({
    queryKey: ['land-days', of?.photo, of?.kind, layerId], // a layer drawn again has a newer day
    queryFn: () => getJson<LandDays>(base ?? ''),
    enabled: !!base,
    staleTime: LONG,
    refetchInterval: (query) => (query.state.data?.reading ? ASK_AGAIN_MS : false),
    retry: askWhileAway, // the map is whole without it
  });
  const landed = of && `${of.photo}|${of.kind}`;
  const newest = days.data?.newest_day;
  const [isNew, setIsNew] = useState(false);
  useEffect(() => setIsNew(!!landed && !!newest && newSinceLastVisit(landed, newest)), [landed, newest]);
  // what the map holds now: the map's own layer gives way only once the day is drawn, or the farm would be bare in between
  const [onMap, setOnMap] = useState<{ layerId: string; picture: DayPicture | null } | null>(null);
  const drawn = onMap && onMap.layerId === layerId ? onMap.picture : null;
  const picture = useQuery<DayPicture, ServerError>({
    queryKey: ['land-day', of?.photo, of?.kind, layerId, chosen],
    queryFn: () => getJson<DayPicture>(`${base}/${chosen}`),
    enabled: !!base && !!chosen,
    staleTime: LONG,
    retry: askWhileAway,
    // while a day is read what is drawn stays, and the key says that day: figures and day always belong together
    placeholderData: drawn ?? undefined,
  });
  const wanted = chosen && !picture.isError ? (picture.data ?? null) : null;
  useEffect(() => {
    if (!map || !layerId) return;
    const apply = () => {
      draw(map, wanted, layerId);
      setOnMap({ layerId, picture: wanted });
    };
    if (map.isStyleLoaded()) apply();
    else map.once('idle', apply);
    map.on('style.load', apply);
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
    };
  }, [map, layerId, wanted]);
  // the picture goes with the map of the land it is of
  useEffect(
    () => () => {
      try {
        if (map && layerId) draw(map, null, layerId);
      } catch {
        /* the map went first */
      }
      setOnMap(null); // come back to before the map is idle, the layer would else count as drawn on a day that is gone
    },
    [map, layerId],
  );
  const photo = of?.photo ?? null;
  const drawnDay = drawn?.day ?? null;
  const { drew } = land;
  useEffect(() => {
    if (!photo) return;
    drew(photo, drawnDay);
    return () => drew(photo, null);
  }, [photo, drawnDay, drew]);
  if (!of || !layerId) return null;
  return {
    layerId,
    photo: of.photo,
    kind: of.kind,
    days: days.data,
    day: drawnDay,
    said: drawn?.legend ? saidOn(drawn.legend) : null,
    choose: (day) => land.choose(of.photo, day),
    isNew,
    reading: !!chosen && (picture.isFetching || (!!wanted && drawn !== wanted)),
    problem: chosen && picture.isError ? picture.error.message : null,
    fields: drawn?.fields ?? null,
    fieldsAt: drawn?.fields_at,
  };
}
