import { createContext, useContext, useEffect } from 'react';

// Fields lists the land by its registered parcels: the parcel first, the fields on it under it. Two panels bring the rows, the
// reader's own fields (FieldTaps) and the plots Ingabe found (FoundPlots), and each keeps its own; this says where each row
// stands: under its parcel (LandByParcel), or nowhere while another parcel is open.

/** Where a field's row stands: in an element of the list by parcel; null: not shown now; undefined: in the panel's own list. */
export type RowPlace = HTMLElement | null | undefined;

/** Rows of a list before "more": a photo can hold hundreds of plots. */
export const ROWS_FIRST = 12;

export interface LandPlaces {
  /** By what the row is found by ("Field 7", "Plot 12"). */
  of: (photo: string, called: string) => RowPlace;
  /** Whether a row is among the first ones, before "more": a parcel is listed with all of its fields or not at all. Undefined
   * where the row stands in the panel's own list. */
  first: (photo: string, called: string) => boolean | undefined;
  /** Which of these rows the land does not know: plots that were found, or a field drawn, after it was asked for. */
  unknown: (photo: string, called: string[]) => string;
  askAgain: (photo: string) => void;
  /** One parcel is open: its card has the place of everything else in Fields, but the rows of its own fields. */
  oneOpen: boolean;
  /** A photo whose fields are listed now tells it, so that its parcels are asked for. */
  list: (photo: string, listed: boolean) => void;
}

const LandPlacesContext = createContext<LandPlaces | null>(null);
export const LandPlacesProvider = LandPlacesContext.Provider;

/** The places of a photo's rows (`rows`: what each is found by) while it lists them. */
export function useLandPlaces(
  photo: string | null | undefined,
  listed: boolean,
  rows: string[],
): Pick<LandPlaces, 'oneOpen'> & { of: (called: string) => RowPlace; first: (called: string) => boolean | undefined } {
  const places = useContext(LandPlacesContext);
  const list = places?.list;
  useEffect(() => {
    if (!photo || !listed) return;
    list?.(photo, true);
    return () => list?.(photo, false);
  }, [photo, listed, list]);
  const unknown = (photo && listed && places?.unknown(photo, rows)) || '';
  const askAgain = places?.askAgain;
  useEffect(() => {
    if (photo && unknown) askAgain?.(photo); // once for the same rows: one that stays unknown stands in the panel's own list
  }, [photo, unknown, askAgain]);
  return {
    oneOpen: places?.oneOpen ?? false,
    of: (called) => (photo ? places?.of(photo, called) : undefined),
    first: (called) => (photo ? places?.first(photo, called) : undefined),
  };
}
