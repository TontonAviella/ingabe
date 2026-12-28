import type { ReactNode } from 'react';
import { ParcelNumber } from '@/components/ParcelNumber';
import type { OpenParcel } from '@/hooks/useParcels';
import { dayMonthYear } from '@/lib/dates';

// What the land register's map says of one parcel, the same on the map and in Fields: how large it is first, then its number and
// where it lies, as with a village or a cell.

/** What a parcel is called where its neighbours are too: "Parcel 1554". */
export const parcelName = ({ parcel }: OpenParcel): string => `Parcel ${parcel.properties.number}`;

/** Where it lies, from the district down to its own number: the last step of the line at the top of the map. */
export function parcelPlace({ parcel }: OpenParcel): string[] {
  const { district, sector, cell, village } = parcel.properties;
  return [...[district, sector, cell, village].filter((name): name is string => !!name), `Parcel ${parcel.properties.number}`];
}

/** What stands before a question about it: its number is all Sage needs to find it. */
export const parcelAbout = ({ parcel }: OpenParcel): string => `Parcel ${parcel.properties.upi}:`;

/** `sized`: how large it is stands over the list already, and is a line of it here only where the square metres say more. */
export function ParcelFactsList({ open, sized = false, children }: { open: OpenParcel; sized?: boolean; children?: ReactNode }) {
  const { upi, number, size, village, cell, sector, district, use, at } = open.parcel.properties;
  const [short, exact] = (size ?? '').split(' (');
  const rows = [
    ['Registered size', sized && exact ? exact.replace(')', '') : null],
    ['Village', village],
    ['Cell', cell],
    ['Sector', sector],
    ['District', district],
    ['Land use', use],
    ['Centre', `${at[1].toFixed(5)}, ${at[0].toFixed(5)}`],
  ].filter((row): row is [string, string] => !!row[1]);
  return (
    <>
      {!sized && (
        <div>
          <p className="m-0 flex items-baseline gap-1.5">
            <span className="text-[20px] leading-none font-semibold text-fg tabular-nums">{short || 'No size'}</span>
            <span className="text-fg-muted">{short ? 'registered' : 'in the register'}</span>
          </p>
          {exact && <p className="m-0 mt-1 text-fg-muted tabular-nums">{exact.replace(')', '')}</p>}
        </div>
      )}
      <p className="m-0 text-[14px] leading-none">
        <ParcelNumber upi={upi} number={number} />
      </p>
      <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="text-fg-muted">{label}</dt>
            <dd className="m-0 break-words text-right text-fg">{value}</dd>
          </div>
        ))}
      </dl>
      {children}
      <p className="m-0 border-t border-white/[0.07] pt-2 text-[11px] leading-snug text-fg-muted">
        {open.source}, read {dayMonthYear(new Date(open.read_on))}. Its lines can be about {open.lines_m} m off on a drone photo.
      </p>
    </>
  );
}
