import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { keepIt, readKept } from '@/lib/keptRecord';
import { isPlace, kindLike, landInFocus, landLayer, landShown, landsBeside, landsOn, NO_LAND } from '@/lib/landMaps';
import { shownAtFirst } from '@/lib/openingView';
import type { MapLayer } from '@/lib/types';

const KEY = 'ingabe.layersShown';
const LAND_KEY = 'ingabe.landShown'; // by the photo's layer: the kind of map, not its layer, which is a new one after each redraw
const NONE: readonly MapLayer[] = [];

export interface LandChoice {
  shown: (photo: string) => string | null;
  /** The piece of land the key on the map and the list under Layers speak of (landMaps.ts). */
  focus: string | null;
  /** Speak of this one instead, on the same map of it where it has that; where it has none the other's goes off the map all the same. */
  go: (photo: string) => void;
  /** Speak of the farm again after a parcel or a place, as the button "Whole farm" says, and show no map that is still on its way. */
  home: () => void;
  /** Speak of this parcel or place no more: its map gives way to the farm's, or goes where the farm has none. Who had put the maps away
   * gets none back. */
  leave: (photo: string) => void;
  /** Something was asked for that takes a while. Whether nothing else was since: an answer that comes after that changes nothing a
   * person sees. */
  waiting: () => () => boolean;
  /** Show this map of the photo's land in place of the one before; null puts them away. It shows its newest day, or `day`. A place's
   * map puts the farms' away, and a farm's the places': one map at a time. One that was only just made shows once the map's list has it,
   * unless something else was asked for meanwhile; until then the one before stays. */
  show: (photo: string, kind: string | null, day?: string | null) => void;
  /** The day a person chose for the map that shows (ISO); null: the newest. Kept for this visit alone, so nobody comes back
   * to figures of a day they have forgotten. */
  day: (photo: string) => string | null;
  /** One photo at a time is on an earlier day: choosing one puts the others back on their newest. */
  choose: (photo: string, day: string | null) => void;
  /** The earlier day that is drawn on this photo now; null: its newest. Behind `day` while a day is read or cannot be. */
  drawn: (photo: string) => string | null;
  drew: (photo: string, day: string | null) => void;
}

const has = (layers: readonly MapLayer[], photo: string, kind: string) =>
  layers.some((layer) => landLayer(layer)?.photo === photo && landLayer(layer)?.kind === kind);

const onDay = (photo: string, day: string | null) => (before: Record<string, string | null>) =>
  day ? { [photo]: day } : { ...before, [photo]: null };

/** Which layers are not drawn. What a person switched on or off counts first and is kept on this device; before that
 * `shownAtFirst` decides. Of the maps of one photo's land one shows at a time (`land`). `byPerson` holds only the layers a
 * person switched off: the answers read from a layer that is off just to keep the photo clear (its close looks) still
 * show. */
export function useHiddenLayers(layers: readonly MapLayer[] = NONE, farm = true) {
  const [chosen, setChosen] = useState(() => readKept<boolean>(KEY));
  const [lands, setLands] = useState(() => readKept<string>(LAND_KEY));
  const [days, setDays] = useState<Record<string, string | null>>({});
  const [asked, setAsked] = useState<string | null>(null); // the land a person, or Sage for them, turned to last
  const [drawnDays, setDrawn] = useState<Record<string, string | null>>({});
  const turns = useRef(0); // how often a person, or Sage for them, asked for other land, another map or another day
  const [coming, setComing] = useState<{ photo: string; kind: string; day: string | null } | null>(null); // made, and not in the map's list yet
  const waiting = useCallback(() => {
    turns.current += 1;
    const mine = turns.current;
    setComing(null);
    return () => turns.current === mine;
  }, []);
  const turned = useCallback(
    (to: string | null) => {
      waiting();
      setAsked(to);
    },
    [waiting],
  );
  const isShown = useCallback(
    (layer: MapLayer) => {
      const land = landLayer(layer);
      if (land) return landShown(layers, land.photo, lands) === land.kind;
      return chosen[layer.id] ?? (!farm || shownAtFirst(layer, layers));
    },
    [chosen, farm, lands, layers],
  );
  const hidden = useMemo(() => layers.filter((layer) => !isShown(layer)).map((layer) => layer.id), [layers, isShown]);
  const byPerson = useMemo(() => layers.filter((layer) => chosen[layer.id] === false).map((layer) => layer.id), [layers, chosen]);
  const choose = useCallback(
    (photo: string, day: string | null) => {
      turned(photo);
      setDays(onDay(photo, day));
    },
    [turned],
  );
  const drew = useCallback(
    (photo: string, day: string | null) => setDrawn((before) => ((before[photo] ?? null) === day ? before : { ...before, [photo]: day })),
    [],
  );
  const show = useCallback(
    (photo: string, kind: string | null, day: string | null = null) => {
      if (kind && !has(layers, photo, kind)) {
        waiting();
        return setComing({ photo, kind, day });
      }
      turned(photo);
      setDays(onDay(photo, day));
      const away = kind ? landsBeside(layers, photo).map((other) => [other, NO_LAND]) : [];
      const now = { ...Object.fromEntries(away), [photo]: kind ?? NO_LAND };
      setLands((before) => ({ ...before, ...now }));
      keepIt(LAND_KEY, { ...readKept<string>(LAND_KEY), ...now }); // what another window chose meanwhile stays
    },
    [layers, turned, waiting],
  );
  useEffect(() => {
    if (coming && has(layers, coming.photo, coming.kind)) show(coming.photo, coming.kind, coming.day);
  }, [coming, layers, show]);
  const focus = useMemo(() => landInFocus(layers, lands, asked), [layers, lands, asked]);
  const go = useCallback(
    (photo: string) => {
      const now = focus && landShown(layers, focus, lands);
      const like = kindLike(layers, photo, now);
      if (like) {
        if (photo !== focus || !now) show(photo, like);
        return;
      }
      if (focus && now) show(focus, null);
      turned(photo); // none of its maps is here yet: the list under Layers offers them
    },
    [focus, layers, lands, show, turned],
  );
  const leave = useCallback(
    (photo: string) => {
      const now = landShown(layers, photo, lands);
      const farm = landsOn(layers, true).find((one) => !isPlace(one));
      const its = now && farm && kindLike(layers, farm, now);
      if (farm && its) return show(farm, its);
      if (now) show(photo, null);
      turned(null); // and the list under Layers speaks of it no longer
    },
    [layers, lands, show, turned],
  );
  const home = useCallback(() => {
    if (focus && isPlace(focus)) leave(focus);
    else waiting();
  }, [focus, leave, waiting]);
  const land = useMemo<LandChoice>(
    () => ({
      shown: (photo) => landShown(layers, photo, lands),
      focus,
      go,
      home,
      leave,
      waiting,
      show,
      day: (photo) => days[photo] ?? null,
      choose,
      drawn: (photo) => drawnDays[photo] ?? null,
      drew,
    }),
    [layers, lands, focus, go, home, leave, waiting, show, days, choose, drawnDays, drew],
  );
  const toggle = useCallback(
    (layerId: string) => {
      const of = landLayer(layers.find((layer) => layer.id === layerId) ?? ({} as MapLayer));
      if (of) return show(of.photo, hidden.includes(layerId) ? of.kind : null);
      const now = { [layerId]: hidden.includes(layerId) };
      setChosen((before) => ({ ...before, ...now }));
      keepIt(KEY, { ...readKept<boolean>(KEY), ...now });
    },
    [hidden, layers, show],
  );
  return { hidden, byPerson, toggle, land };
}
