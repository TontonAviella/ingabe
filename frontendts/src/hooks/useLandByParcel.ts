import { useCallback, useMemo, useState } from 'react';
import { type LandWithFields, type OpenParcel, useAskForFieldsAgain, useLandWithFields } from '@/hooks/useParcels';
import { type LandPlaces, ROWS_FIRST, type RowPlace } from '@/lib/landPlaces';

const NO_PARCEL = 'none';
const NO_PHOTOS: string[] = [];

const isFound = (called: string) => /^(Plot|Parcel) /.test(called); // the rest are fields that a person outlined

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

/** The parcels of several photos as one list. How much of a parcel is covered is said of one photo: two can show the same ground. */
function together(photos: LandWithFields[][]): LandWithFields[] {
  const lands = new Map<string, LandWithFields>();
  for (const land of photos.flat()) {
    const [name, before] = [land.upi ?? NO_PARCEL, lands.get(land.upi ?? NO_PARCEL)];
    lands.set(name, before ? { ...before, covered: null, fields: [...before.fields, ...land.fields] } : land);
  }
  const none = lands.get(NO_PARCEL);
  return [...[...lands.values()].filter((land) => land !== none), ...(none ? [none] : [])];
}

/** Whether it is known which parcels the listed fields lie on: of all of them, not yet, or it cannot be asked just now. */
export type FieldsKnown = 'all' | 'reading' | 'away';

/** The list of Fields by the land: the parcels that the listed fields lie on, and the place of each field's row in it. `photos`:
 * the farm photos on the map. `wanted`: Fields or a parcel is open, so that is worth asking. */
export function useLandByParcel(photos: string[], there: boolean, wanted: boolean, open: OpenParcel | null) {
  const [listing, setListing] = useState<Record<string, number>>({}); // how many panels list a photo's fields now
  const [slots, setSlots] = useState<Record<string, HTMLElement>>({});
  const listed = Object.keys(listing).filter((id) => listing[id] > 0);
  const of = (listed.length ? listed : photos.slice(0, 1)).join();
  const asked = useMemo(() => (of ? of.split(',') : NO_PHOTOS), [of]);
  const { known, asking, away } = useLandWithFields(wanted ? asked : NO_PHOTOS, there);
  const fieldsKnown: FieldsKnown = away ? 'away' : asking || !asked.every((photo) => known.has(photo)) ? 'reading' : 'all';
  const lands = useMemo(() => together(asked.flatMap((photo) => [known.get(photo) ?? []])), [asked, known]);
  const askAgain = useAskForFieldsAgain();
  const list = useCallback<LandPlaces['list']>((id, on) => setListing((now) => ({ ...now, [id]: (now[id] ?? 0) + (on ? 1 : -1) })), []);
  // An element is kept once it is there: React hands a ref null and then the element again on every render, and answering the
  // null would render again, without end.
  const setPlace = useCallback((upi: string | null, element: HTMLElement | null) => {
    const name = upi ?? NO_PARCEL;
    if (element) setSlots((now) => (now[name] === element ? now : { ...now, [name]: element }));
  }, []);
  const openUpi = open?.parcel.properties.upi ?? null;
  const places = useMemo<LandPlaces>(() => {
    const parcelOf = new Map<string, Map<string, string>>(); // by photo: each has its own "Plot 3"
    const rows = new Map<string, Set<string>>();
    for (const [photo, itsLands] of known) {
      const its = new Map<string, string>();
      for (const land of itsLands)
        for (const field of land.fields) if (openUpi ? land.upi === openUpi : field.most) its.set(field.called, land.upi ?? NO_PARCEL);
      parcelOf.set(photo, its);
      rows.set(photo, firstRows(itsLands));
    }
    return {
      of: (photo, called): RowPlace => {
        const parcel = parcelOf.get(photo)?.get(called);
        if (parcel) return slots[parcel] ?? null;
        return openUpi ? null : undefined; // a field that is not known yet stands in its panel's own list
      },
      first: (photo, called) => (parcelOf.get(photo)?.has(called) ? rows.get(photo)?.has(called) : undefined),
      unknown: (photo, called) => {
        const its = known.get(photo);
        const names = new Set(its?.flatMap(({ fields }) => fields.map((field) => field.called)));
        return its ? called.filter((name) => !names.has(name)).join() : '';
      },
      askAgain,
      list,
      oneOpen: openUpi !== null,
    };
  }, [known, openUpi, slots, list, askAgain]);
  return { lands, fieldsKnown, places, setPlace };
}
