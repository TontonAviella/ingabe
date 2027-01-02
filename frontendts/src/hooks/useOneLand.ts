import { useEffect, useRef } from 'react';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import { isPlace, landsOn, parcelLand } from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';

/** One piece of land at a time, the one a person, or Sage for them, turned to last: the registered parcel whose card is open, the field
 * or plot of a farm whose card is open, or the land whose map shows. Opening a parcel or a field takes other land's map off the map, and
 * shows its own in that place where it has one here; going to other land from the key, the list or a chat closes the card that was open.
 * On 2027-01-02 Parcel 1366 was open, and stood over the question box, beside a key that read "Parcel 1552, Green plants 0.56". The map of
 * a farm, a cell or a district stays while a parcel is open: the parcel lies in it. Every order of these steps was tried on a model of
 * them (TLA+, 2027-01-02). `parcel`: the number of the open one. `field`: the open one, and the photo of its farm. */
export function useOneLand({
  parcel,
  field,
  closeParcel,
  closeField,
  land,
  layers,
}: {
  parcel: string | null;
  field: { name: string; photo: string } | null;
  closeParcel: () => void;
  closeField: () => void;
  land: Pick<LandChoice, 'focus' | 'shown' | 'go' | 'leave'>;
  layers: readonly MapLayer[];
}) {
  const mapped = landsOn(layers, true);
  const turnTo = (to: string, from: string) => {
    if (mapped.includes(to)) land.go(to);
    else if (isPlace(from)) land.leave(from);
  };
  const now = useRef({ closeParcel, closeField, turnTo });
  now.current = { closeParcel, closeField, turnTo };

  const shows = land.focus && land.shown(land.focus) ? land.focus : null;
  const own = parcel && parcelLand(parcel);
  const another = own && shows !== own && shows?.startsWith(parcelLand('')) ? shows : null;
  const ownBefore = useRef<string | null>(null);
  useEffect(() => {
    const opened = ownBefore.current !== own;
    ownBefore.current = own;
    if (!own) return;
    if (opened) now.current.closeField();
    if (another && opened) now.current.turnTo(own, another);
    else if (another) now.current.closeParcel();
  }, [own, another]);

  const farm = field?.photo ?? null;
  const open = field && `${field.photo} ${field.name}`;
  // another farm lies beside this one, not over it: other land only where this one has maps of its own to turn to
  const over = farm && shows && shows !== farm && (isPlace(shows) || mapped.includes(farm)) ? shows : null;
  const openBefore = useRef<string | null>(null);
  useEffect(() => {
    const opened = openBefore.current !== open;
    openBefore.current = open;
    if (!farm || !over) return;
    if (opened) now.current.turnTo(farm, over);
    else now.current.closeField();
  }, [open, farm, over]);
}
