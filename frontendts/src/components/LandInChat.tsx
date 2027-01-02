import { Loader2, X } from 'lucide-react';
import { MapButtons } from '@/components/LandTabs';
import { parcelName } from '@/components/ParcelCard';
import { noMapsOf } from '@/components/ParcelMaps';
import { useKeysGoOn } from '@/hooks/useCardFocus';
import type { LandChoice } from '@/hooks/useHiddenLayers';
import type { LandDay } from '@/hooks/useLandDay';
import { type Lands, useLandMaps } from '@/hooks/useLandMaps';
import type { OpenParcel } from '@/hooks/useParcels';
import { isPlace, landCalled, landWithin, parcelLand } from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';

/** The registered parcel, village, cell, sector or district a question to Sage is about. */
export interface LandAsked {
  /** What its maps are known by (lib/landMaps.ts). */
  photo: string;
  name: string;
  /** What tells it from another of that name: a parcel's whole number, or where a place lies. */
  whole: string;
  size?: string | null;
  /** Why the satellite has nothing of it. */
  none?: string | null;
}

/** The parcel or the place a question typed now is about: the parcel whose card is open, else the one whose map shows. null: the farm,
 * or the whole map. */
export function landAsked(
  open: OpenParcel | null,
  { focus, shown }: Pick<LandChoice, 'focus' | 'shown'>,
  layers: readonly MapLayer[],
): LandAsked | null {
  if (open) {
    const { upi, size } = open.parcel.properties;
    return { photo: parcelLand(upi), name: parcelName(open), whole: upi, size: size?.split(' (')[0], none: noMapsOf(open) };
  }
  if (!focus || !isPlace(focus) || !shown(focus)) return null;
  const [name, within] = [landCalled(focus, layers), landWithin(focus)];
  return { photo: focus, name, whole: focus.startsWith(parcelLand('')) ? within : `${name}${within && ` in ${within}`}` };
}

/** On top of the box a question to Sage is typed in: the land that question will be about, by its name, with its five maps one tap away
 * (Roger, 2027-01-02: "that button should be right there in Sage Panel so that it would be easy to spot for users and continue talking
 * with Sage in that regard"). It stands there exactly while a question goes out under that name. `dates`: the map that shows, for a day
 * that was chosen. `onSee`: one of the maps was asked for, or the one that shows once more: the map goes back to the land. */
export function LandInChat({
  of,
  dates,
  onSee,
  onLeave,
  ...lands
}: Lands & { of: LandAsked; dates: LandDay | null; onSee: () => void; onLeave: () => void }) {
  const maps = useLandMaps(lands, of.photo, of.none);
  const then = dates?.photo === of.photo && dates.day ? dates.said : null;
  const on = maps.rows.find((row) => row.kind === maps.shown);
  const reading = maps.asking || (maps.rows.some((row) => row.making) && !maps.rows.some(maps.can));
  const shown = on && [then?.word ?? on.word, then?.when ?? on.when, on.mixed].filter(Boolean).join(', ');
  const mixed = maps.rows.find((row) => row.mixed)?.mixed;
  const keysGoOn = useKeysGoOn(() => document.querySelector<HTMLElement>('input[aria-label="Ask Sage"]')); // the question box under it
  return (
    <section
      aria-label={`${of.name}, from the satellite`}
      // on a phone that lies on its side the maps stand beside the name, or the question box would be below the edge of the screen
      className="grid shrink-0 grid-cols-[minmax(0,1fr)_auto] border-b border-white/[0.07] px-2 pt-2 pb-1.5 sideways:grid-cols-[minmax(0,1fr)_auto_auto] sideways:items-center sideways:gap-x-3 sideways:py-1"
    >
      <div className="flex min-w-0 items-baseline gap-2 pl-2">
        <h3 title={of.whole} className="m-0 truncate text-[14px] leading-5 font-semibold text-fg">
          {of.name}
        </h3>
        {of.size && <span className="shrink-0 text-[13px] text-fg-soft tabular-nums">{of.size}</span>}
      </div>
      <button
        type="button"
        aria-label={`Leave ${of.name}`}
        title={`Stop asking about ${of.name}`}
        onClick={(e) => {
          keysGoOn(e);
          onLeave();
        }}
        className="relative mr-1 flex size-5 cursor-pointer items-center justify-center rounded-full text-fg-muted after:absolute after:-inset-3 hover:text-fg pointer-fine:after:-inset-1.5 sideways:col-start-3 sideways:row-span-2"
      >
        <X className="size-4" aria-hidden="true" />
      </button>
      {maps.asking && <div className="col-span-full h-[70px] sideways:hidden" aria-hidden="true" />}
      <div className="col-span-full pt-1 empty:hidden sideways:col-span-1 sideways:col-start-2 sideways:row-span-2 sideways:row-start-1 sideways:pt-0">
        <MapButtons
          maps={{
            ...maps,
            show: (row) => {
              maps.show(row);
              onSee();
            },
          }}
          label={`Maps of ${of.name}`}
          read={(row, isOn) => (isOn && then ? { ...then, earlier: true } : row)}
          figures
          onAgain={onSee}
        />
      </div>
      <p
        role="status"
        className="col-span-full m-0 flex min-h-4 items-center gap-1.5 px-2 pt-0.5 text-[11.5px] leading-4 text-fg-muted sideways:col-span-1 sideways:col-start-1"
      >
        {maps.none ? (
          maps.none
        ) : reading ? (
          <>
            <Loader2 className="size-3.5 shrink-0 animate-spin" aria-hidden="true" />
            Reading the satellite…
          </>
        ) : shown ? (
          <span className={then ? 'text-caramel' : ''}>{shown}</span>
        ) : (
          <span>
            <span className="sideways:hidden">{`Newest from the satellite${mixed ? `, ${mixed}` : ''}. `}</span>
            Tap one to see it on the map.
          </span>
        )}
      </p>
      {maps.problem && (
        // nothing red on Sage's side (TroubleBox)
        <p role="alert" className="col-span-full m-0 px-2 pt-0.5 text-[12px] leading-snug text-fg">
          {maps.problem}
        </p>
      )}
    </section>
  );
}
