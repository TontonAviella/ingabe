import type { ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { RowPlace } from '@/lib/landPlaces';

/** A field's row where it stands now (lib/landPlaces.ts): under its parcel, in the panel's own list, or nowhere. */
export function InPlace({ at, children }: { at: RowPlace; children: ReactNode }) {
  if (at === undefined) return children;
  return at && createPortal(children, at);
}
