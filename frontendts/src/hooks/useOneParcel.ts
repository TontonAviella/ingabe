import { useEffect, useRef } from 'react';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { landsOn, parcelLand } from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';

/** One registered parcel at a time: the one a person turned to last. Opening a parcel takes another parcel's map off the map, and shows
 * its own in that place where it has one here; going to another parcel from the key closes the one that was open. On 2027-01-02 Parcel
 * 1366 was open, and stood over the question box, beside a key that read "Parcel 1552, Green plants 0.56". The map of a farm, a cell or a
 * district stays: the parcel lies in it. `open`: the number of the parcel that is open. */
export function useOneParcel(
  open: string | null,
  close: () => void,
  land: Pick<LandChoice, 'focus' | 'shown' | 'go' | 'leave'>,
  layers: readonly MapLayer[],
) {
  const now = useRef({ close, land, layers });
  now.current = { close, land, layers };
  const before = useRef<string | null>(null);
  const own = open && parcelLand(open);
  const other = own && land.focus !== own && land.focus?.startsWith(parcelLand('')) ? land.focus : null;
  useEffect(() => {
    const justOpened = before.current !== own;
    before.current = own;
    if (!own || !other) return;
    const { close, land, layers } = now.current;
    if (!justOpened) close();
    else if (land.shown(other) && landsOn(layers, true).includes(own)) land.go(own);
    else land.leave(other);
  }, [own, other]);
}
