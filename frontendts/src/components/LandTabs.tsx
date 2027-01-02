import { Loader2 } from 'lucide-react';
import { isLandKey, LandGlyph } from '@/components/LandScene';
import { Trouble } from '@/components/Trouble';
import { type LandMapRow, type Lands, useLandMaps } from '@/hooks/useLandMaps';
import { type OwnLand, ownReading } from '@/lib/landMaps';

/** What the map that shows reads on an earlier day: `at` is how far along its strip that lies. */
export interface ThatDay {
  word?: string;
  figure?: string;
  when?: string;
  at: number | null;
}

/** The maps of one piece of land as a row of small drawings, each with this land's reading in it: one shows at a time, the others are
 * one tap away (Roger, 2026-12-23 and 24). `read`: what each says here, and of whom where that is not the land the row is of.
 * `figures`: the figure stands under each name as well. `onAgain`: the one that shows was pressed once more. */
export function MapButtons({
  maps,
  label,
  read,
  figures = false,
  onAgain,
}: {
  maps: ReturnType<typeof useLandMaps>;
  label: string;
  read: (row: LandMapRow, on: boolean) => Partial<ThatDay> & { whose?: string; earlier?: boolean };
  figures?: boolean;
  onAgain?: () => void;
}) {
  const rows = maps.rows.filter((row) => isLandKey(row.key) && row.colours.length && !row.cannot);
  if (rows.length < 2) return null;
  return (
    <div role="group" aria-label={label} className="flex">
      {rows.map((row) => {
        const on = maps.shown === row.kind;
        const can = maps.can(row);
        const offered = maps.offers(row);
        const busy = maps.busy(row) || (row.making && !can && !figures);
        const { word, figure, at, when, whose, earlier } = read(row, on);
        const said = can && figure && [word, figure, figures && when].filter(Boolean).join(', ');
        return (
          <button
            key={row.key}
            type="button"
            aria-pressed={on}
            aria-label={said ? `${row.name}${whose ? ` of ${whose}` : ''}: ${said}` : row.name}
            title={figures && said ? `${row.name}: ${said}` : undefined}
            disabled={!offered || maps.waiting}
            onClick={() => (on ? onAgain?.() : maps.show(row))}
            // in a row with figures each name keeps one line, and the longer ones take more of the width
            className={`relative flex min-h-11 flex-col items-center gap-0.5 rounded-[9px] px-0.5 py-1 text-[10.5px] leading-[1.15] enabled:cursor-pointer ${figures ? 'flex-auto whitespace-nowrap sideways:flex-row sideways:justify-center sideways:gap-1.5' : 'min-w-0 flex-1'} ${on ? 'bg-white/[0.09] font-semibold text-fg' : 'text-fg-muted enabled:hover:bg-white/[0.05]'}`}
          >
            {isLandKey(row.key) && (
              <LandGlyph
                of={row.key}
                colours={row.colours}
                at={can ? (at ?? null) : null}
                className={`size-7 ${busy ? 'opacity-25' : ''}`}
              />
            )}
            {busy && <Loader2 className="absolute top-2.5 size-4 animate-spin text-fg-soft" aria-hidden="true" />}
            <span className="flex flex-col items-center gap-0.5 text-center">
              {row.name}
              {figures && (
                <span className={`h-[14px] text-[12px] leading-[14px] tabular-nums ${earlier ? 'text-caramel' : 'text-fg'}`}>
                  {can ? figure : ''}
                </span>
              )}
            </span>
          </button>
        );
      })}
    </div>
  );
}

/** The other maps of the land that shows, under its own in the map's key. The others read the newest day there is; `thatDay`: the one that
 * shows is of an earlier day, and its drawing with it. `own`: one field or parcel of the farm is open; each map it has a figure of its own
 * on is drawn with that, the others with the farm's. */
export function LandTabs({
  photo,
  thatDay,
  own = null,
  ...lands
}: Lands & { photo: string; thatDay: ThatDay | null; own?: OwnLand | null }) {
  const maps = useLandMaps(lands, photo);
  return (
    <>
      <div className="mt-2 border-t border-white/[0.07] pt-1.5 empty:hidden">
        <MapButtons
          maps={maps}
          label="Maps of this land"
          read={(row, on) => {
            const its = ownReading(own, photo, row.kind, null);
            // a field is open: a map it has no figure of its own on reads the whole farm, where it is a map of that farm
            return { ...(on && thatDay ? thatDay : (its ?? row)), whose: own?.photo === photo && !its ? 'the whole farm' : undefined };
          }}
        />
      </div>
      {maps.problem && (
        <div className="mt-1.5">
          <Trouble className="text-[12px]">{maps.problem}</Trouble>
        </div>
      )}
    </>
  );
}
