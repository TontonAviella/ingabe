import { Loader2 } from 'lucide-react';
import { isLandKey, LandGlyph } from '@/components/LandScene';
import { Trouble } from '@/components/Trouble';
import { type LandMapRow, type Lands, useLandMaps } from '@/hooks/useLandMaps';
import { farmPhotos } from '@/lib/landMaps';
import type { MapLayer } from '@/lib/types';

/** "Thick plants, 0.63, 22 Dec 2026", or what the map would show where it has no reading of its own yet. */
const saidOf = (row: LandMapRow) => (row.word && row.figure ? [row.word, row.figure, row.when].filter(Boolean).join(', ') : row.says);

/** The map's drawing with this land's reading in it; its colours alone where the list could not be had. */
function Swatch({ row, can, on }: { row: LandMapRow; can: boolean; on: boolean }) {
  const ring = on ? 'ring-2 ring-caramel ring-offset-2 ring-offset-panel' : '';
  if (isLandKey(row.key) && row.colours.length)
    return (
      <span className={`mt-0.5 shrink-0 rounded-[8px] bg-white/[0.04] p-0.5 ${ring}`}>
        <LandGlyph of={row.key} colours={row.colours} at={can ? (row.at ?? null) : null} className="size-8" />
      </span>
    );
  return (
    <span
      aria-hidden="true"
      className={`mt-0.5 flex size-5 shrink-0 flex-col overflow-hidden rounded-[6px] ${can ? '' : 'opacity-40'} ${ring}`}
    >
      {row.colours.map((colour) => (
        <span key={colour} className="flex-1" style={{ backgroundColor: colour }} />
      ))}
    </span>
  );
}

/** What the satellites say of the land on a drone photo, as maps that take one another's place: a tap shows one, a tap on
 * the one that shows puts it away. */
export function LandMaps(props: Lands) {
  const photos = farmPhotos(props.map.layers);
  return photos.map((photo) => <PhotoLand key={photo.id} {...props} photo={photo} named={photos.length > 1} />);
}

function PhotoLand({ photo, named, ...lands }: Lands & { photo: MapLayer; named: boolean }) {
  const maps = useLandMaps(lands, photo.id, photo.id);
  if (maps.rows.length === 0) return null;
  const title = named ? `The land on ${photo.name}` : 'The land, from the satellite';
  return (
    <section aria-label={title} className="flex flex-col border-t border-line pt-3">
      <h3 className="m-0 px-2 pb-1 text-[12px] font-semibold text-fg-muted">{title}</h3>
      {maps.rows.map((row) => {
        const on = maps.shown === row.kind;
        const can = maps.can(row);
        // its sentence is of the newest day: not said beside a map of another one
        const says = on && lands.land.drawn(photo.id) ? 'An earlier date is on the map' : saidOf(row);
        return (
          <button
            key={row.key}
            type="button"
            aria-pressed={on}
            disabled={!can || maps.waiting}
            onClick={() => (on ? maps.hide() : maps.show(row))}
            className={`flex min-h-11 w-full items-start gap-2.5 rounded-[10px] px-2 py-2 text-left enabled:cursor-pointer enabled:hover:bg-white/[0.06] ${on ? 'bg-white/[0.08]' : ''}`}
          >
            <Swatch row={row} can={can} on={on} />
            <span className="min-w-0 flex-1">
              <span className={`block text-[14px] leading-snug ${can ? 'text-fg' : 'text-fg-muted'} ${on ? 'font-semibold' : ''}`}>
                {row.name}
              </span>
              <span className="block text-[12px] leading-snug text-fg-muted">
                {row.cannot ?? (row.making && !can ? 'Being read from the satellite: a few minutes the first time' : says)}
              </span>
            </span>
            {(maps.busy(row) || (row.making && !can)) && (
              <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin text-fg-muted" aria-hidden="true" />
            )}
          </button>
        );
      })}
      {maps.problem && <Trouble>{maps.problem}</Trouble>}
    </section>
  );
}
