import { useCallback, useMemo, useState } from 'react';
import { type LandWithFields, type OpenParcel, useLandWithFields } from '@/hooks/useParcels';
import { type LandPlaces, ROWS_FIRST, type RowPlace } from '@/lib/landPlaces';

const NO_PARCEL = 'none';
const NO_FIELDS: LandWithFields[] = [];

const isFound = (called: string) => called.startsWith('Plot ');

/** The rows that are listed before "more", with every field of a parcel or none: those of the parcels that a field of the reader's
 * own is on, which is always listed, and then of the next ones until there are enough. */
function firstRows(lands: LandWithFields[]): Set<string> {
  const first = new Set<string>();
  for (const { fields } of lands) {
    const on = fields.filter(({ most }) => most).map(({ called }) => called);
    if (first.size < ROWS_FIRST || on.some((called) => !isFound(called))) for (const called of on) first.add(called);
  }
  return first;
}

/** The list of Fields by the land: the parcels that the listed fields lie on, and the place of each field's row in it. `photos`:
 * the farm photos on the map. `wanted`: Fields or a parcel is open, so that is worth asking. */
export function useLandByParcel(photos: string[], there: boolean, wanted: boolean, open: OpenParcel | null) {
  const [listing, setListing] = useState<Record<string, number>>({}); // how many panels list a photo's fields now
  const [slots, setSlots] = useState<Record<string, HTMLElement>>({});
  const photo = Object.keys(listing).find((id) => listing[id] > 0) ?? photos[0] ?? null;
  const known = useLandWithFields(wanted ? photo : null, there);
  const lands = photo ? known : NO_FIELDS;
  const list = useCallback<LandPlaces['list']>(
    (id, listed) => setListing((now) => ({ ...now, [id]: (now[id] ?? 0) + (listed ? 1 : -1) })),
    [],
  );
  // An element is kept once it is there: React hands a ref null and then the element again on every render, and answering the
  // null would render again, without end.
  const setPlace = useCallback((upi: string | null, element: HTMLElement | null) => {
    const name = upi ?? NO_PARCEL;
    if (element) setSlots((now) => (now[name] === element ? now : { ...now, [name]: element }));
  }, []);
  const openUpi = open?.parcel.properties.upi ?? null;
  const places = useMemo<LandPlaces>(() => {
    const parcelOf = new Map<string, string>();
    for (const land of known ?? NO_FIELDS)
      for (const field of land.fields) if (openUpi ? land.upi === openUpi : field.most) parcelOf.set(field.called, land.upi ?? NO_PARCEL);
    const of = (id: string, called: string): RowPlace => {
      const parcel = id === photo ? parcelOf.get(called) : undefined;
      if (parcel) return slots[parcel] ?? null;
      return openUpi ? null : undefined; // a field that is not known yet stands in its panel's own list
    };
    const rows = firstRows(known ?? NO_FIELDS);
    const first = (id: string, called: string) => (id === photo && parcelOf.has(called) ? rows.has(called) : undefined);
    return { of, first, list, oneOpen: openUpi !== null };
  }, [known, openUpi, photo, slots, list]);
  return { lands, places, setPlace };
}
