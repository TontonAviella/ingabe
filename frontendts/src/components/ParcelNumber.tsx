import { Check, Copy } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { Parcel } from '@/hooks/useParcels';

/** A parcel's whole number, with the part that is written on the map standing out, and a button that copies it: it is what the
 * land register, an insurer or a buyer asks for, and thirteen signs are easily typed wrong. */
export function ParcelNumber({ upi, number }: Pick<Parcel, 'upi' | 'number'>) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const over = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(over);
  }, [copied]);
  const Icon = copied ? Check : Copy;
  return (
    <span className="inline-flex items-center gap-0.5">
      <span className="whitespace-nowrap tabular-nums">
        <span className="text-fg-soft">{upi.slice(0, upi.length - number.length)}</span>
        <span className="font-semibold text-fg">{number}</span>
      </span>
      <button
        type="button"
        className="-my-3 inline-flex size-11 cursor-pointer items-center justify-center rounded-full text-fg-muted hover:text-fg sm:-my-2 sm:size-8"
        aria-label={`Copy parcel number ${upi}`}
        title="Copy the number"
        onClick={() =>
          navigator.clipboard.writeText(upi).then(
            () => setCopied(true),
            () => setCopied(false), // the browser refused: the number can still be marked and copied by hand
          )
        }
      >
        <Icon className="size-3.5" aria-hidden="true" />
      </button>
      <span role="status" className="text-[12px] text-fg-muted">
        {copied ? 'Copied' : ''}
      </span>
    </span>
  );
}
