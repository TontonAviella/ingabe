import { Loader2 } from 'lucide-react';
import type { Map as MLMap } from 'maplibre-gl';
import { useRef } from 'react';
import { LandPicker } from '@/components/LandPicker';
import { isLandKey, LandGlyph } from '@/components/LandScene';
import { Trouble } from '@/components/Trouble';
import { useKeysGoOn } from '@/hooks/useCardFocus';
import { type LandMapRow, type Lands, useLandMaps } from '@/hooks/useLandMaps';
import { isPlace, landCalled, landsOn } from '@/lib/landMaps';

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

interface Listed extends Lands {
  /** The map itself, which goes to other land when that is chosen. */
  view: MLMap | null;
  /** Takes the maps of a parcel or a place off this map; undefined for who may only look. */
  onTakeOff?: (photo: string, name: string) => void;
}

/** What the satellites say of one piece of land, as maps that take one another's place: a tap shows one, a tap on the one that
 * shows puts it away. It is the land the key on the map speaks of, and the name over the list leads to the others. */
export function LandMaps(props: Listed) {
  const photo = props.land.focus;
  return photo && <MapsOf {...props} photo={photo} />;
}

function TakeOff({ name, onPress }: { name: string; onPress: () => void }) {
  const list = useRef<Element | null>(null);
  const keysGoOn = useKeysGoOn(() => list.current?.querySelector<HTMLElement>('button:enabled'));
  return (
    <button
      type="button"
      onClick={(e) => {
        list.current = e.currentTarget.closest('section');
        keysGoOn(e);
        onPress();
      }}
      className="min-h-11 cursor-pointer self-start rounded-[10px] px-2 text-[13px] text-fg-soft hover:text-fg hover:underline pointer-fine:min-h-9"
    >
      Take {name} off this map
    </button>
  );
}

function MapsOf({ photo, view, onTakeOff, ...lands }: Listed & { photo: string }) {
  const layers = lands.map.layers;
  const maps = useLandMaps(lands, photo);
  const name = landCalled(photo, layers);
  if (maps.rows.length === 0 && landsOn(layers).length < 2) return null; // no farm's photo, and nothing else to choose
  return (
    <section aria-label={`${name}, from the satellite`} className="flex flex-col border-t border-line pt-3">
      <h3 className="m-0 flex min-w-0 items-baseline gap-1.5 px-2 pb-1.5 text-[14px]">
        <LandPicker photo={photo} layers={layers} land={lands.land} map={view} />
        <span className="shrink-0 text-[12px] font-normal text-fg-muted">from the satellite</span>
      </h3>
      {maps.rows.map((row) => {
        const on = maps.shown === row.kind;
        const can = maps.can(row);
        // its sentence is of the newest day: not said beside a map of another one
        const says = on && lands.land.drawn(photo) ? 'An earlier date is on the map' : saidOf(row);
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
      {onTakeOff && isPlace(photo) && <TakeOff key={photo} name={name} onPress={() => onTakeOff(photo, name)} />}
    </section>
  );
}
