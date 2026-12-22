import type { Map as MLMap } from 'maplibre-gl';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useOpenTool } from '@/components/MapDrawer';
import type { SeenPlace } from '@/hooks/useDroneCards';
import { centreOn, type Pin, usePinned } from '@/hooks/usePinned';
import { showOutline } from '@/lib/showOutline';

const CLOSEST_ZOOM = 22; // its single plants show: they are what was looked at

/** The places a close look saw, as one on the land and in the list of its answer: a mark on each while `shown`, and at most
 * one of them open. A tap on its mark opens a place in the list; opening it in the list goes there on the land. */
export function useSeenPlaces(map: MLMap | null, places: SeenPlace[] | undefined, shown: boolean) {
  const openTool = useOpenTool();
  const [opened, setOpened] = useState<string | null>(null);
  // biome-ignore lint/correctness/useExhaustiveDependencies: another answer has other places
  useEffect(() => setOpened(null), [places]);
  const pins = useMemo<Pin[]>(
    () => (shown ? (places ?? []).map(({ mark, name, ...at }) => ({ ...at, key: mark, badge: mark, title: name })) : []),
    [places, shown],
  );
  const tapped = useCallback(
    (pin: Pin) => {
      if (map) centreOn(map, pin);
      openTool?.('questions');
      setOpened(pin.key);
    },
    [map, openTool],
  );
  usePinned(map, pins, tapped, opened);
  const toggle = useCallback(
    (place: SeenPlace) => {
      setOpened(place.mark === opened ? null : place.mark);
      if (place.mark !== opened) showOutline(map, place.ground, [place.lon, place.lat], CLOSEST_ZOOM);
    },
    [map, opened],
  );
  return { opened, toggle };
}
