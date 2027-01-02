import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { keepIt, readKept } from '@/lib/keptRecord';
import { farmToGoBackTo, isPlace, keptOnceShown, kindLike, landInFocus, landLayer, landShown, landsOn, NO_LAND } from '@/lib/landMaps';
import { shownAtFirst } from '@/lib/openingView';
import type { MapLayer } from '@/lib/types';

const KEY = 'ingabe.layersShown';
/** By project, and there by land (landMaps.ts): the kind of map, not its layer, which is a new one after each redraw. By land alone a cell
 * looked at in one project was what another one opened with (2027-01-02). */
const LAND_KEY = 'ingabe.landShown';
type KeptLands = Record<string, Record<string, string>>;
const NONE: readonly MapLayer[] = [];
const NO_CHOICE: Record<string, string> = {};
/** (until 2027-01-02 a word stood there, by land) */
const ofProject = (kept: KeptLands, project: string) => (typeof kept[project] === 'object' ? kept[project] : NO_CHOICE);

export interface LandChoice {
  shown: (photo: string) => string | null;
  /** The piece of land the key on the map and the list under Layers speak of (landMaps.ts). */
  focus: string | null;
  /** Speak of this one instead, on the same map of it where it has that; where it has none what shows goes off the map all the same. */
  go: (photo: string) => void;
  /** Speak of the farm again after a parcel or a place, as the button "Whole farm" says, and show no map that is still on its way. Where
   * there is no farm the button reads "Whole map", and what shows stays. */
  home: () => void;
  /** Speak of this parcel or place no more: its map gives its place back to the farm's (to those of both, where two farms had shown), or
   * goes where the farm has none. Who had put the maps away gets none back. */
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
 * show. `project`: the choice of a land's map is this project's own. */
export function useHiddenLayers(layers: readonly MapLayer[] = NONE, farm = true, project = '') {
  const [chosen, setChosen] = useState(() => readKept<boolean>(KEY));
  const [kept, setKept] = useState<KeptLands>(() => readKept(LAND_KEY));
  const lands = ofProject(kept, project);
  const keep = useCallback(
    (now: Record<string, string>) => {
      const add = (before: KeptLands) => ({ ...before, [project]: { ...ofProject(before, project), ...now } });
      setKept(add);
      keepIt(LAND_KEY, add(readKept(LAND_KEY))); // what another window chose meanwhile stays
    },
    [project],
  );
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
      keep(kind ? keptOnceShown(layers, lands, photo, kind) : { [photo]: NO_LAND });
    },
    [keep, lands, layers, turned, waiting],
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
      // none of its maps is here yet: the list under Layers offers them, and no other land's lies on the map meanwhile
      const seen = layers.flatMap((layer) => landLayer(layer)?.photo ?? []).filter((one) => landShown(layers, one, lands));
      keep(Object.fromEntries(seen.map((one) => [one, NO_LAND])));
      turned(photo);
    },
    [keep, focus, layers, lands, show, turned],
  );
  const leave = useCallback(
    (photo: string) => {
      const now = landShown(layers, photo, lands);
      const farm = farmToGoBackTo(layers, lands);
      const its = now && farm && kindLike(layers, farm, now);
      if (farm && its) return show(farm, its);
      if (now) show(photo, null);
      turned(null); // and the list under Layers speaks of it no longer
    },
    [layers, lands, show, turned],
  );
  const home = useCallback(() => {
    if (focus && isPlace(focus) && landsOn(layers).some((one) => !isPlace(one))) leave(focus);
    else waiting();
  }, [focus, layers, leave, waiting]);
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
