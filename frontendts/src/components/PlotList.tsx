import type { ExpressionSpecification } from 'maplibre-gl';
import { type ButtonHTMLAttributes, type FocusEvent, type ReactNode, useState } from 'react';
import { InPlace } from '@/components/InPlace';
import type { PlotListData } from '@/hooks/useDroneCards';
import { ROWS_FIRST, useLandPlaces } from '@/lib/landPlaces';

// The plots of an answer as a list beside the map. The list is the legend: a row's bar has the colour its plot has on
// the land, a row and its plot light up together, and a tap on either opens the plot's card.

// From few plants a square metre to many, one colour going darker, on a photo that is green and brown. A plot's colour
// is its plants against the fullest plot's (the server's `share`), so the scale fits any crop.
const STEPS = [0.45, 0.6, 0.75, 0.95];
const COLOURS = ['#cfe9ec', '#8fcbd2', '#4aa5b0', '#177f8c', '#0a5a66'];

function plantColour(share: number): string {
  return COLOURS[STEPS.filter((step) => share >= step).length];
}

/** The same scale for the map. */
export const BY_PLANTS = [
  'step',
  ['get', 'share'],
  COLOURS[0],
  ...STEPS.flatMap((step, i) => [step, COLOURS[i + 1]]),
] as unknown as ExpressionSpecification;

/** What a row does with its plot on the land: lights it up under the pointer or the keyboard, goes to it on a tap. */
function onTheLand(number: number, onLight: (number: number | null) => void, onOpen: (number: number) => void) {
  return {
    onMouseEnter: () => onLight(number),
    onMouseLeave: () => onLight(null),
    // only for the keyboard: a tap goes to the plot, and must not leave a line around it that nobody asked for
    onFocus: (e: FocusEvent<HTMLElement>) => onLight(e.currentTarget.matches(':focus-visible') ? number : null),
    onBlur: () => onLight(null),
    onClick: () => onOpen(number),
  };
}

/** `rest`: how many rows are not among the first. */
function AllPlots({ all, rest, onChange }: { all: boolean; rest: number; onChange: (all: boolean) => void }) {
  if (rest <= 0) return null;
  return (
    <button
      type="button"
      onClick={() => onChange(!all)}
      className="mt-1 min-h-11 cursor-pointer self-start rounded-full px-2 text-[13px] font-semibold text-caramel hover:text-caramel-hi pointer-fine:min-h-9"
    >
      {all ? 'Show fewer' : `Show ${rest} more`}
    </button>
  );
}

export function PlotList({
  list,
  coloured,
  lit,
  onLight,
  onOpen,
}: {
  list: PlotListData;
  /** The bars take the plots' colours on the land (plants); else they only show size. */
  coloured: boolean;
  lit: number | null;
  onLight: (number: number | null) => void;
  onOpen: (number: number) => void;
}) {
  const [all, setAll] = useState(false);
  const rows = all ? list.rows : list.rows.slice(0, ROWS_FIRST);
  const lights = (number: number) => onTheLand(number, onLight, onOpen);
  return (
    <div className="flex flex-col gap-3">
      {rows.length > 0 && (
        <div className="flex flex-col">
          <div className="grid grid-cols-[minmax(0,5.5rem)_1fr_auto] gap-3 px-2 pb-1 text-[12px] text-fg-muted">
            <span />
            <span>{list.columns[0]}</span>
            <span>{list.columns[1]}</span>
          </div>
          <ul className="m-0 flex list-none flex-col p-0">
            {rows.map((row) => (
              <li key={row.number}>
                <button
                  type="button"
                  {...lights(row.number)}
                  className={`grid min-h-11 w-full cursor-pointer grid-cols-[minmax(0,5.5rem)_1fr_auto] items-center gap-3 rounded-[10px] px-2 text-left text-[14px] text-fg pointer-fine:min-h-9 ${lit === row.number ? 'bg-white/10' : ''}`}
                >
                  <span className="truncate font-semibold">{row.name}</span>
                  <span className="flex items-center gap-2 text-[13px] text-fg-soft tabular-nums">
                    <span
                      aria-hidden="true"
                      className="h-2 rounded-full ring-1 ring-white/25"
                      style={{
                        width: `${Math.max(3, row.share * 78)}%`,
                        background: coloured ? plantColour(row.share) : 'var(--color-fg-subtle)',
                      }}
                    />
                    {row.rate}
                  </span>
                  <span className="font-semibold tabular-nums">{row.value}</span>
                </button>
              </li>
            ))}
          </ul>
          <AllPlots all={all} rest={list.rows.length - ROWS_FIRST} onChange={setAll} />
        </div>
      )}
      {list.apart.map((group) => (
        <div key={group.label} className="flex flex-col gap-1.5 px-2">
          <span className="text-[14px] font-semibold text-fg">{group.label}</span>
          <span className="flex flex-wrap gap-1.5">
            {group.plots.map((plot) => (
              <button
                key={plot.number}
                type="button"
                {...lights(plot.number)}
                className={`min-h-11 cursor-pointer rounded-full border border-line px-3 text-[13px] text-fg-soft pointer-fine:min-h-8 sm:px-2.5 ${lit === plot.number ? 'bg-white/10 text-fg' : ''}`}
              >
                {plot.name}
              </button>
            ))}
          </span>
        </div>
      ))}
    </div>
  );
}

/** A piece of land in Fields: its name, what is known of it, its size. A field a person outlined and a plot Ingabe found
 * read the same. */
export function LandRow({
  name,
  called,
  more,
  size,
  lit,
  ...button
}: {
  name: string;
  /** What it is without the farm's own name ("Plot 12"): its card finds its way back to the row by it. */
  called: string;
  more?: string | null;
  size: string;
  lit: boolean;
} & ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      data-land={called}
      {...button}
      className={`flex min-h-12 w-full cursor-pointer items-center justify-between gap-3 rounded-[10px] px-2 py-1 text-left hover:bg-white/[0.06] ${lit ? 'bg-white/10' : ''}`}
    >
      <span className="flex min-w-0 flex-col">
        <span className="truncate text-[14px] font-semibold">{name}</span>
        {more && <span className="text-[13px] leading-snug text-fg-muted">{more}</span>}
      </span>
      <span className="shrink-0 text-[13px] text-fg-soft tabular-nums">{size}</span>
    </button>
  );
}

/** The plots of the photo in Fields, by number, while they are drawn on the land. What is said of them comes first in the
 * drawer and is about every plot, the fields people outlined too. Those come from their own panel (FieldTaps), in the same rows:
 * who drew a line is not what a reader asks (Roger, 2026-12-22). Where the registered parcels are known each row stands under
 * its parcel (lib/landPlaces.ts). */
export function FoundPlots({
  photo,
  said,
  rows,
  all,
  onAll,
  lit,
  onLight,
  onOpen,
  children,
}: {
  photo: string;
  /** How many, how much of the photo they cover, and what they leave out. */
  said: string;
  rows: PlotListData['rows'];
  /** Whether the reader has unfolded the whole list. */
  all: boolean;
  onAll: (all: boolean) => void;
  lit: number | null;
  onLight: (number: number | null) => void;
  onOpen: (number: number) => void;
  /** Under the list: what a person took off it. */
  children?: ReactNode;
}) {
  const byNumber = [...rows].sort((a, b) => a.number - b.number);
  const { of, first, oneOpen } = useLandPlaces(
    photo,
    true,
    byNumber.map((row) => row.called),
  );
  const soon = byNumber.filter((row, i) => first(row.called) ?? i < ROWS_FIRST);
  const list = (all || oneOpen ? byNumber : soon).map((row) => (
    <InPlace key={row.number} at={of(row.called)}>
      <li>
        <LandRow
          name={row.name}
          called={row.called}
          more={row.more}
          size={row.value}
          lit={lit === row.number}
          {...onTheLand(row.number, onLight, onOpen)}
        />
      </li>
    </InPlace>
  ));
  if (oneOpen) return <>{list}</>;
  return (
    <>
      <p className="order-first mx-1 my-0 text-[14px] leading-snug text-fg-soft">{said}</p>
      <section aria-label="Land on this photo" className="order-last mx-1 flex flex-col text-fg">
        <ul className="-mx-2 my-0 flex list-none flex-col p-0">{list}</ul>
        <div className="-mx-2 flex flex-col">
          <AllPlots all={all} rest={rows.length - soon.length} onChange={onAll} />
        </div>
        {children}
      </section>
    </>
  );
}
