import { Copy } from 'lucide-react';
import type { Parcel } from '@/hooks/useParcels';
import { copyText } from '@/lib/copyText';

/** A parcel's whole number, with the part that is written on the map standing out, and a button that copies it: it is what the
 * land register, an insurer or a buyer asks for, and thirteen signs are easily typed wrong. */
export function ParcelNumber({ upi, number }: Pick<Parcel, 'upi' | 'number'>) {
  return (
    <span className="inline-flex items-center gap-0.5">
      <span className="whitespace-nowrap tabular-nums">
        <span className="text-fg-soft">{upi.slice(0, upi.length - number.length)}</span>
        <span className="font-semibold text-fg">{number}</span>
      </span>
      <button
        type="button"
        className="relative -my-3 inline-flex size-11 cursor-pointer items-center justify-center rounded-full text-fg-muted hover:text-fg sm:-my-2 pointer-fine:size-8"
        aria-label={`Copy parcel number ${upi}`}
        title="Copy the number"
        onClick={() => copyText(upi, 'Parcel number')}
      >
        <Copy className="size-3.5" aria-hidden="true" />
      </button>
    </span>
  );
}
