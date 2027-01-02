import { ChevronLeft, ChevronRight, X, ZoomIn } from 'lucide-react';
import { type ReactNode, useEffect, useRef } from 'react';
import { PANEL_FONT } from '@/components/CardAnswer';
import { GroundLook } from '@/components/GroundLook';
import { featureFieldRows, featureReading } from '@/lib/featureFields';
import { photoRows } from '@/lib/inspectionPhoto';
import { PLAIN } from '@/lib/landButtons';

// What was tapped on the map, in one quiet card. A hexagon of the satellite view leads with its reading (the
// figure, what it means, the day it is for) and keeps the rest small under it; anything else is a short list of
// what it holds.
//
// Roger, 2026-11-23: the panel (a white card with a table headed "Attribute | Value", the layer's type beside its
// name) looked immature; everything must be professional and minimal.

/** The Escape key closes a card, unless it is meant for something being typed. */
export function useEscape(onClose: () => void) {
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !(e.target as Element | null)?.closest?.('input, textarea, [contenteditable]')) close.current();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
}

/** The card itself, for whatever was tapped: its small heading, the way to it and the way out. */
export function TappedCard({
  label,
  heading,
  title,
  tall = false,
  onZoom,
  onClose,
  children,
}: {
  /** What the card is, for whoever hears the page. */
  label: string;
  heading: ReactNode;
  /** The heading in full, where it can be cut off. */
  title?: string;
  /** The card is what is looked at (a photo), more than the place on the map it is about: it may take the place's room. */
  tall?: boolean;
  onZoom: () => void;
  onClose: () => void;
  children: ReactNode;
}) {
  useEscape(onClose);
  const button =
    'flex size-11 pointer-fine:size-7 shrink-0 cursor-pointer items-center justify-center rounded-full text-fg-muted hover:bg-white/[0.08] hover:text-fg';
  // on a phone: no higher than the room the map keeps for what was tapped (MapDrawer.roomOnPhone), and never under the map's name
  const height = tall ? 'max-lg:max-h-[min(60vh,calc(100dvh-13.5rem))]' : 'max-lg:max-h-[calc(50dvh-2.5rem)]';
  return (
    <section
      aria-label={label}
      className={`absolute bottom-24 left-4 z-[1] flex max-lg:bottom-32 max-h-[60vh] ${height} w-64 max-w-[calc(100%-2rem)] flex-col gap-2 overflow-auto rounded-[14px] border border-white/10 bg-panel/90 p-3 text-[12px] text-fg-soft shadow-[0_8px_24px_rgba(0,0,0,0.35)] backdrop-blur-md`}
      style={{ fontFamily: PANEL_FONT }}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate text-[12px] font-semibold text-fg-muted" title={title}>
          {heading}
        </span>
        <span className="-my-2.5 -mr-2.5 flex pointer-fine:-my-1 pointer-fine:-mr-1">
          <button type="button" className={button} aria-label="Zoom to it" title="Zoom to it" onClick={onZoom}>
            <ZoomIn className="size-4.5 pointer-fine:size-3.5" aria-hidden="true" />
          </button>
          <button type="button" className={button} aria-label="Close" title="Close" onClick={onClose}>
            <X className="size-4.5 pointer-fine:size-3.5" aria-hidden="true" />
          </button>
        </span>
      </div>
      {children}
    </section>
  );
}

export function FeaturePanel({
  layerName,
  properties,
  photoUrl,
  photo,
  among,
  on,
  onZoom,
  onClose,
}: {
  /** The layer the tapped thing belongs to; none when the layer is no longer on the map. */
  layerName?: string;
  properties: Record<string, unknown> | null | undefined;
  /** A camera point of a photo inspection shows its photo. */
  photoUrl?: string | null;
  /** The same photo by its layer and SHA-256: a photo taken on the ground can have Sage's close look under it. */
  photo?: { layerId: string; sha256: string } | null;
  /** Several photos lay under the tap: which one this is, and the way to the one before or after it. */
  among?: { at: number; count: number; step: (by: 1 | -1) => void };
  /** The registered parcel under the tap: a square of a satellite's map says on whose number it lies, and leads to that parcel's card. */
  on?: { name: string; open: () => void } | null;
  onZoom: () => void;
  onClose: () => void;
}) {
  const reading = properties ? featureReading(properties) : null;
  const rows = !properties
    ? []
    : photoUrl
      ? photoRows(properties)
      : featureFieldRows(properties).filter((row) => !reading?.said.includes(row.key));
  const beside =
    'absolute top-1/2 flex size-11 pointer-fine:size-9 -translate-y-1/2 cursor-pointer items-center justify-center rounded-full bg-black/60 text-white hover:bg-black/80';
  return (
    <TappedCard
      label="What you tapped"
      heading={photoUrl ? (among ? `Photo ${among.at + 1} of ${among.count}` : 'Photo') : (layerName ?? 'On the map')}
      title={layerName}
      tall={Boolean(photoUrl)}
      onZoom={onZoom}
      onClose={onClose}
    >
      {photoUrl && (
        <div className="relative">
          <a href={photoUrl} target="_blank" rel="noreferrer" title="Open the full photo">
            <img src={photoUrl} alt="The photo taken here" loading="lazy" className="w-full rounded-[10px]" />
          </a>
          {among && (
            <>
              <button type="button" className={`${beside} left-1.5`} aria-label="Photo before" onClick={() => among.step(-1)}>
                <ChevronLeft className="size-5" aria-hidden="true" />
              </button>
              <button type="button" className={`${beside} right-1.5`} aria-label="Next photo" onClick={() => among.step(1)}>
                <ChevronRight className="size-5" aria-hidden="true" />
              </button>
            </>
          )}
        </div>
      )}
      {photoUrl && photo && <GroundLook key={`${photo.layerId}/${photo.sha256}`} layerId={photo.layerId} sha256={photo.sha256} />}
      {reading && (
        <div>
          <div className="flex items-baseline gap-1.5">
            <span className="text-[20px] font-semibold leading-none text-fg tabular-nums">{reading.value}</span>
            <span className="text-fg-muted">{reading.label}</span>
          </div>
          {reading.when && <p className="m-0 mt-1.5 leading-snug">{reading.when}</p>}
        </div>
      )}
      {reading && on && (
        <button
          type="button"
          className={`${PLAIN} flex shrink-0 items-center justify-between gap-2`}
          title="See this parcel"
          onClick={on.open}
        >
          On {on.name}
          <ChevronRight className="size-4 text-fg-muted" aria-hidden="true" />
        </button>
      )}
      {rows.length > 0 && (
        <dl className={`m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 ${reading ? 'border-t border-white/[0.07] pt-2' : ''}`}>
          {rows.map((row) => (
            <div key={row.key} className="contents">
              {/* the column's own name, for whoever needs it: on the label, since the row itself has no box */}
              <dt className="text-fg-muted" title={row.key}>
                {row.label}
              </dt>
              <dd className="m-0 break-words text-right text-fg">{row.value}</dd>
            </div>
          ))}
        </dl>
      )}
    </TappedCard>
  );
}
