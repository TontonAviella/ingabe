import { ChevronUp, X, ZoomIn } from 'lucide-react';
import type { ReactNode } from 'react';
import { PANEL_FONT } from '@/components/CardAnswer';
import { useEscape } from '@/components/FeaturePanel';
import { ParcelFactsList, parcelName } from '@/components/ParcelCard';
import type { OpenParcel } from '@/hooks/useParcels';

// A parcel that is open on a phone (Roger, 2026-12-28: "we can't see parcel right"): the land is what is looked at, so what the
// register says of it is one low strip over the question box, and the rest comes when it is asked for. Until then a card lay over
// the lower half of the map. MapDrawer keeps the strip its room: above it, or beside it on a phone held sideways.

export function ParcelStrip({
  open,
  more,
  onMore,
  maps,
  onZoom,
  onClose,
}: {
  open: OpenParcel;
  /** All that is known of it is shown, not only the one line. */
  more: boolean;
  onMore: (more: boolean) => void;
  /** The way to its own maps from the satellite. */
  maps?: ReactNode;
  onZoom: () => void;
  onClose: () => void;
}) {
  useEscape(onClose);
  const { size, village, cell } = open.parcel.properties;
  const where = [village && `${village} village`, cell].filter(Boolean).join(', ');
  const button = 'flex size-11 shrink-0 cursor-pointer items-center justify-center rounded-full text-fg-muted hover:text-fg';
  return (
    <section
      aria-label={parcelName(open)}
      className="absolute inset-x-3 bottom-32 z-[1] flex max-h-[calc(50dvh-2.5rem)] landscape:right-auto landscape:w-80 flex-col overflow-hidden rounded-[16px] border border-white/10 bg-panel/95 text-[13px] text-fg-soft shadow-[0_8px_24px_rgba(0,0,0,0.35)]"
      style={{ fontFamily: PANEL_FONT }}
    >
      <div className="flex shrink-0 items-center pr-1.5">
        <button
          type="button"
          aria-expanded={more}
          className="flex min-h-[68px] min-w-0 flex-1 cursor-pointer items-center gap-2 py-2 pl-4 text-left"
          onClick={() => onMore(!more)}
        >
          <span className="min-w-0 flex-1">
            <span className="flex items-baseline gap-2.5 text-[17px] leading-tight text-fg tabular-nums">
              <span className="font-semibold">{parcelName(open)}</span>
              {size && <span>{size.split(' (')[0]}</span>}
            </span>
            {where && <span className="mt-1 block truncate text-[13px] leading-tight">{where}</span>}
          </span>
          <ChevronUp className={`size-5 shrink-0 text-caramel ${more ? 'rotate-180' : ''}`} aria-hidden="true" />
          <span className="sr-only">{more ? 'Less about it' : 'More about it'}</span>
        </button>
        <button type="button" className={button} aria-label="Zoom to it" title="Zoom to it" onClick={onZoom}>
          <ZoomIn className="size-5" aria-hidden="true" />
        </button>
        <button type="button" className={button} aria-label="Close" title="Close" onClick={onClose}>
          <X className="size-5" aria-hidden="true" />
        </button>
      </div>
      {more && (
        <div className="flex flex-col gap-2 overflow-auto border-t border-white/[0.07] px-4 pt-3 pb-3.5">
          <ParcelFactsList open={open} sized maps={maps} />
        </div>
      )}
    </section>
  );
}
