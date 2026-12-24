import { Loader2 } from 'lucide-react';
import { isLandKey, LandGlyph } from '@/components/LandScene';
import { Trouble } from '@/components/Trouble';
import { type Lands, useLandMaps } from '@/hooks/useLandMaps';
import { isPlace } from '@/lib/landMaps';

/** What the map that shows reads on an earlier day: `at` is how far along its strip that lies. */
export interface ThatDay {
  word?: string;
  figure?: string;
  at: number | null;
}

/** The maps of the land that shows, each as its own small drawing with this land's reading in it: one shows at a time, the others are
 * one tap away (Roger, 2026-12-23 and 24). `layerId`: the layer of the map that shows. The others read the newest day there is;
 * `thatDay`: the one that shows is of an earlier day, and its drawing with it. */
export function LandTabs({ photo, layerId, thatDay, ...lands }: Lands & { photo: string; layerId: string; thatDay: ThatDay | null }) {
  const maps = useLandMaps(lands, photo, isPlace(photo) ? layerId : photo);
  const rows = maps.rows.filter((row) => isLandKey(row.key) && row.colours.length && !row.cannot);
  if (rows.length < 2) return null;
  return (
    <>
      <div role="group" aria-label="Maps of this land" className="mt-2 flex border-t border-white/[0.07] pt-1.5">
        {rows.map((row) => {
          const on = maps.shown === row.kind;
          const can = maps.can(row);
          const busy = maps.busy(row) || (row.making && !can);
          const { word, figure, at } = on && thatDay ? thatDay : row;
          return (
            <button
              key={row.key}
              type="button"
              aria-pressed={on}
              aria-label={word && figure ? `${row.name}: ${word}, ${figure}` : row.name}
              disabled={!can || maps.waiting}
              onClick={() => !on && maps.show(row)}
              className={`relative flex min-h-11 min-w-0 flex-1 flex-col items-center gap-0.5 rounded-[9px] px-0.5 py-1 text-[10.5px] leading-[1.15] enabled:cursor-pointer ${on ? 'bg-white/[0.09] font-semibold text-fg' : 'text-fg-muted enabled:hover:bg-white/[0.05]'}`}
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
              <span className="text-center">{row.name}</span>
            </button>
          );
        })}
      </div>
      {maps.problem && (
        <div className="mt-1.5">
          <Trouble className="text-[12px]">{maps.problem}</Trouble>
        </div>
      )}
    </>
  );
}
