import { useCallback, useMemo, useState } from 'react';
import { shownAtFirst } from '@/lib/openingView';
import type { MapLayer } from '@/lib/types';

const KEY = 'ingabe.layersShown';
const NONE: readonly MapLayer[] = [];

function read(): Record<string, boolean> {
  try {
    const kept = JSON.parse(localStorage.getItem(KEY) ?? '{}');
    return kept && typeof kept === 'object' ? kept : {};
  } catch {
    return {}; // blocked storage or an unreadable value: the layers show as they do at first
  }
}

/** Which layers are not drawn. What a person switched on or off counts first and is kept on this device; before that
 * `shownAtFirst` decides. `byPerson` holds only the layers a person switched off: the answers read from a layer that
 * is off just to keep the photo clear (its close looks) still show. */
export function useHiddenLayers(layers: readonly MapLayer[] = NONE, farm = true) {
  const [chosen, setChosen] = useState(read);
  const isShown = useCallback((layer: MapLayer) => chosen[layer.id] ?? (!farm || shownAtFirst(layer, layers)), [chosen, farm, layers]);
  const hidden = useMemo(() => layers.filter((layer) => !isShown(layer)).map((layer) => layer.id), [layers, isShown]);
  const byPerson = useMemo(() => layers.filter((layer) => chosen[layer.id] === false).map((layer) => layer.id), [layers, chosen]);
  const toggle = useCallback(
    (layerId: string) => {
      const next = { ...chosen, [layerId]: hidden.includes(layerId) };
      setChosen(next);
      try {
        localStorage.setItem(KEY, JSON.stringify(next));
      } catch {
        // private window or blocked storage: the choice lasts for this visit only
      }
    },
    [chosen, hidden],
  );
  return { hidden, byPerson, toggle };
}
