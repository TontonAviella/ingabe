import { useCallback, useMemo, useState } from 'react';
import { landLayer, landShown, NO_LAND } from '@/lib/landMaps';
import { shownAtFirst } from '@/lib/openingView';
import type { MapLayer } from '@/lib/types';

const KEY = 'ingabe.layersShown';
const LAND_KEY = 'ingabe.landShown'; // by the photo's layer: the kind of map, not its layer, which is a new one after each redraw
const NONE: readonly MapLayer[] = [];

function read<T>(key: string): Record<string, T> {
  try {
    const kept = JSON.parse(localStorage.getItem(key) ?? '{}');
    return kept && typeof kept === 'object' ? kept : {};
  } catch {
    return {}; // blocked storage or an unreadable value: the layers show as they do at first
  }
}

function keep(key: string, value: unknown) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // private window or blocked storage: the choice lasts for this visit only
  }
}

export interface LandChoice {
  shown: (photo: string) => string | null;
  /** Show this map of the photo's land in place of the one before; null puts them away. */
  show: (photo: string, kind: string | null) => void;
}

/** Which layers are not drawn. What a person switched on or off counts first and is kept on this device; before that
 * `shownAtFirst` decides. Of the maps of one photo's land one shows at a time (`land`). `byPerson` holds only the layers a
 * person switched off: the answers read from a layer that is off just to keep the photo clear (its close looks) still
 * show. */
export function useHiddenLayers(layers: readonly MapLayer[] = NONE, farm = true) {
  const [chosen, setChosen] = useState(() => read<boolean>(KEY));
  const [lands, setLands] = useState(() => read<string>(LAND_KEY));
  const isShown = useCallback(
    (layer: MapLayer) => {
      const land = landLayer(layer);
      if (land) return landShown(layers, land.photo, lands[land.photo]) === land.kind;
      return chosen[layer.id] ?? (!farm || shownAtFirst(layer, layers));
    },
    [chosen, farm, lands, layers],
  );
  const hidden = useMemo(() => layers.filter((layer) => !isShown(layer)).map((layer) => layer.id), [layers, isShown]);
  const byPerson = useMemo(() => layers.filter((layer) => chosen[layer.id] === false).map((layer) => layer.id), [layers, chosen]);
  const show = useCallback((photo: string, kind: string | null) => {
    setLands((before) => {
      const next = { ...before, [photo]: kind ?? NO_LAND };
      keep(LAND_KEY, next);
      return next;
    });
  }, []);
  const land = useMemo<LandChoice>(() => ({ shown: (photo) => landShown(layers, photo, lands[photo]), show }), [layers, lands, show]);
  const toggle = useCallback(
    (layerId: string) => {
      const of = landLayer(layers.find((layer) => layer.id === layerId) ?? ({} as MapLayer));
      if (of) return show(of.photo, hidden.includes(layerId) ? of.kind : null);
      const next = { ...chosen, [layerId]: hidden.includes(layerId) };
      setChosen(next);
      keep(KEY, next);
    },
    [chosen, hidden, layers, show],
  );
  return { hidden, byPerson, toggle, land };
}
