import { ChevronUp, Layers3 } from 'lucide-react';
import type { Map as MLMap } from 'maplibre-gl';
import { type ReactNode, useEffect, useRef, useState } from 'react';
import { PANEL_FONT } from '@/components/CardAnswer';
import { DateButton, DateChoice } from '@/components/LandDates';
import { LandPicker } from '@/components/LandPicker';
import { isLandKey, LandGlyph, type LandKey, LandScene } from '@/components/LandScene';
import { LandTabs } from '@/components/LandTabs';
import { shortPhone } from '@/components/MapDrawer';
import { Trouble, TroubleBox } from '@/components/Trouble';
import { LAND_ON_A_DAY, type LandDay } from '@/hooks/useLandDay';
import type { Lands } from '@/hooks/useLandMaps';
import { isPlace, landCalled, landLayer, type OwnLand, ownReading, shareAlong } from '@/lib/landMaps';

// The map's key: one quiet card, a block for each layer on the map that declares one (layer metadata
// "mundi:legend"). A block says more than which colour is which. A layer on a scale shows the scale as one strip
// with this picture's own value marked on it; a layer that is one reading shows the figure and a gauge of where
// it sits in its range. A layer that only lists colours keeps a short list.
//
// Roger, 2026-11-23: the key (a white box headed "Legend" with two lists of thirteen swatches) looked immature;
// everything must be professional and minimal, with few things asking for the eye.
//
// Roger, 2026-12-23, on a phone, where the key waited behind a button: "you can't see numbers and know what's the purpose in few
// seconds". A map that has a figure for the farm says it at all times: what it is, the figure and what it means, the colours,
// and what a person does with it (Headline).
//
// Roger, 2026-12-24, on the maps of the land: "it capture the whole story ... you can teach even child. we wanna see it everywhere".
// Such a map (`scene`) leads with a drawing of what it measures, its own reading in the light, then two words, then the figure.
//
// Roger, 2027-01-02, after the farm's leaf water stood beside an answer about one parcel: "there's no messy for Users to confuse Cards
// on different parcels". A map of the land begins with whose land it is, and its word, figure and drawing are of that land.

export interface LayerLegend {
  /** The whole key in words: what a screen reader reads, and the heading of a plain list. */
  title: string;
  items: Array<{ label: string; range?: string; color: string }>;
  /** A short name and the day or days the picture is for, when the layer gives them. */
  name?: string;
  when?: string;
  /** The place it is of, where it is no farm's. */
  land?: string;
  /** The items' colours as one strip from `low` to `high`, with words at its ends, numbers where its classes
   * change, and a mark where this picture's own value falls. */
  scale?: {
    colors: string[];
    low: number;
    high: number;
    low_word: string;
    high_word: string;
    ticks?: Array<{ at: number; label: string }>;
    /** `label` where the figure is not already said in large (`value`). */
    mark?: { at: number; label?: string; says: string };
  };
  /** A map of the land: which drawing its strip grows into (LandScene). */
  scene?: string;
  /** The levels along its strip, each with where it ends (a share of the strip), and which of them this land is at. */
  levels?: Array<{ name: string; word?: string; to: number }>;
  level?: number;
  /** What a reading is called along the strip, where that is said finer than by its level. */
  words?: Array<{ word: string; to: number }>;
  /** What its reading is called in two words: "Thick plants". */
  word?: string;
  /** One reading, with a few words beside it. */
  value?: string;
  value_note?: string;
  /** What the map measures, in a sentence: "How green and thick the plants are." On an earlier day, what the newest reads. */
  use?: string;
  /** Where the readings (`from` to `to`) sit in a range (`low` to `high`). */
  gauge?: { low: number; high: number; from: number; to: number; low_label: string; high_label: string; caption: string; says: string };
  notes?: Array<{ label: string; color?: string }>;
}

/** A key, and the map source whose layer declares it. */
type Shown = LayerLegend & { from?: string };

const LEGEND_KEY = 'mundi:legend';

/** Legends declared by visible map layers (layer metadata "mundi:legend"), without duplicates. */
function visibleLegends(map: MLMap): Shown[] {
  const seen = new Set<string>();
  const legends: Shown[] = [];
  for (const layer of map.getStyle()?.layers ?? []) {
    const legend = (layer.metadata as Record<string, unknown> | undefined)?.[LEGEND_KEY] as LayerLegend | undefined;
    // a block needs something to show: colours to list, or a scale or a reading of its own
    if (!legend || !(legend.items?.length || legend.scale || legend.value)) continue;
    if (map.getLayoutProperty(layer.id, 'visibility') === 'none') continue;
    if (layer.minzoom !== undefined && map.getZoom() < layer.minzoom) continue; // not drawn this far out: nothing to explain
    const from = 'source' in layer ? String(layer.source) : undefined;
    const key = JSON.stringify([legend, legend.scene && from]); // two farms may read the same: each has its own block and its name
    if (seen.has(key)) continue;
    seen.add(key);
    legends.push({ ...legend, from });
  }
  return legends;
}

/** How far along a range a value lies, in percent. */
const along = (value: number, low: number, high: number) => shareAlong(value, low, high) * 100;

/** The colours in their order, each saying its range to a pointer held over it. */
function Strip({ legend, colors }: { legend: LayerLegend; colors: string[] }) {
  return (
    <span className="flex h-2 overflow-hidden rounded-full">
      {colors.map((color, i) => (
        // keyed by place: a strip's places are its order, and two may share a colour
        <span key={i} className="flex-1" style={{ backgroundColor: color }} title={legend.items?.[i]?.label} />
      ))}
    </span>
  );
}

type Pictured = LayerLegend & { scene: LandKey; scale: NonNullable<LayerLegend['scale']>; levels: NonNullable<LayerLegend['levels']> };

/** The key of a map of the land. One that was saved before 2026-12-24 has no drawing until the night draws it again. */
const pictured = (legend: LayerLegend): Pictured | null =>
  isLandKey(legend.scene) && legend.scale ? { ...legend, scene: legend.scene, scale: legend.scale, levels: legend.levels ?? [] } : null;

/** How far along its strip this land's own reading lies, 0 to 1. */
const readingAt = ({ scale }: Pictured) => (scale.mark ? shareAlong(scale.mark.at, scale.low, scale.high) : null);

/** What the map measures, drawn, with its levels by name and this land's own in the light. `numbers`: with the figures where the
 * colours change, for who opened the key to read them. */
function Picture({ legend, numbers = false }: { legend: Pictured; numbers?: boolean }) {
  const { colors, low, high, ticks = [], mark } = legend.scale;
  const levels = legend.levels.map(({ name, to }, i) => ({ name, from: i ? legend.levels[i - 1].to : 0, to, own: i === legend.level }));
  const own = levels.find((level) => level.own);
  return (
    <span className="block" title={mark?.says}>
      <LandScene of={legend.scene} colours={colors} at={readingAt(legend)} level={own ? [own.from, own.to] : null} />
      <span className="flex text-[10.5px] leading-4 whitespace-nowrap" aria-hidden="true">
        {levels.map(({ name, from, to, own }) => (
          <span
            key={name}
            className={`flex min-w-0 justify-center ${own ? 'text-[12px] font-semibold text-fg' : 'text-fg-muted'}`}
            style={{ width: `${(to - from) * 100}%` }}
          >
            {name}
          </span>
        ))}
      </span>
      {numbers && ticks.length > 0 && (
        <span className="relative mt-0.5 block h-3 text-[10px] leading-none text-fg-subtle" aria-hidden="true">
          {ticks.map((tick) => (
            <span key={tick.at} className="absolute -translate-x-1/2 tabular-nums" style={{ left: `${along(tick.at, low, high)}%` }}>
              {tick.label}
            </span>
          ))}
        </span>
      )}
    </span>
  );
}

/** What the map measures: "Leaf water · NDMI". A place's map that was drawn before 2027-01-02 has the place's name there. */
const measured = (legend: LayerLegend, photo?: string) =>
  photo && isPlace(photo) && !legend.land ? legend.title.split(' in ')[0] : (legend.name ?? legend.title);

/** The key as one field or parcel of the farm reads on it: its own level, word and figure in place of the farm's. `newest`: what it
 * reads now, while an earlier day is on the map. */
function asRead(legend: LayerLegend, { figure, at }: { figure: string; at: number }, newest: string | null): LayerLegend {
  const { scale, levels = [], words } = legend;
  const level = levels.findIndex(({ to }) => at < to);
  const its = levels.at(level);
  const word = words?.find(({ to }) => at < to) ?? words?.at(-1);
  return {
    ...legend,
    level: level < 0 ? levels.length - 1 : level,
    word: word?.word ?? its?.word ?? its?.name,
    value: figure,
    value_note: undefined,
    gauge: undefined, // the farm's own year
    use: newest ? `The newest reads ${newest}.` : legend.use,
    scale: scale && { ...scale, mark: { at: scale.low + at * (scale.high - scale.low), says: `It reads ${figure}.` } },
  };
}

/** The level this land is at, the largest words of the card, and its figure. */
function Word({ legend }: { legend: LayerLegend }) {
  return (
    <span className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
      <span className="text-[23px] font-bold leading-tight tracking-[-0.01em] text-fg">{legend.word}</span>
      <span className="text-[16px] font-medium text-fg-soft tabular-nums">{legend.value}</span>
    </span>
  );
}

/** The land's figure in large with what it means beside it: what a person reads first. */
function Figure({ legend }: { legend: LayerLegend }) {
  return (
    <span className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
      <span className="text-[22px] font-semibold leading-none text-fg tabular-nums">{legend.value}</span>
      {legend.value_note && <span className="text-[12.5px] leading-snug text-fg-soft">{legend.value_note}</span>}
    </span>
  );
}

function Scale({ legend }: { legend: LayerLegend & { scale: NonNullable<LayerLegend['scale']> } }) {
  const { colors, low, high, low_word, high_word, ticks = [], mark } = legend.scale;
  const at = mark ? along(mark.at, low, high) : 0;
  return (
    <>
      <div className={`relative ${mark?.label ? 'mt-5' : 'mt-2.5'}`}>
        {mark?.label && (
          <span
            className="absolute -top-4 -translate-x-1/2 text-[10.5px] font-semibold leading-none text-fg tabular-nums"
            // the figure stays inside the card when the mark is near an end
            style={{ left: `${Math.min(92, Math.max(8, at))}%` }}
            title={mark.says}
          >
            {mark.label}
          </span>
        )}
        <Strip legend={legend} colors={colors} />
        {mark && (
          <span
            aria-hidden="true"
            className="absolute -top-0.5 h-3 w-[2px] -translate-x-1/2 rounded-full bg-white shadow-[0_0_0_1.5px_var(--color-panel)]"
            style={{ left: `${at}%` }}
          />
        )}
      </div>
      <div className="relative mt-1 h-3.5 text-[10.5px] leading-none text-fg-muted" aria-hidden="true">
        <span className="absolute left-0">{low_word}</span>
        {ticks.map((tick) => (
          <span key={tick.at} className="absolute -translate-x-1/2 tabular-nums" style={{ left: `${along(tick.at, low, high)}%` }}>
            {tick.label}
          </span>
        ))}
        <span className="absolute right-0">{high_word}</span>
      </div>
      {mark && <span className="sr-only">{mark.says}</span>}
    </>
  );
}

function Gauge({ gauge, color }: { gauge: NonNullable<LayerLegend['gauge']>; color: string }) {
  const from = along(gauge.from, gauge.low, gauge.high);
  const to = along(gauge.to, gauge.low, gauge.high);
  // a reading with no spread is still a mark wide enough to see, and stays inside the track
  const width = Math.max(4, to - from);
  return (
    <div className="mt-2" title={gauge.says}>
      <div className="relative h-1.5 rounded-full bg-white/[0.12]">
        <span
          className="absolute inset-y-0 rounded-full"
          style={{ left: `${Math.min(from, 100 - width)}%`, width: `${width}%`, backgroundColor: color }}
        />
      </div>
      <div className="mt-1 flex justify-between gap-2 text-[10.5px] leading-none tabular-nums" aria-hidden="true">
        <span className="text-fg-muted">{gauge.low_label}</span>
        <span className="text-fg-subtle">{gauge.caption}</span>
        <span className="text-fg-muted">{gauge.high_label}</span>
      </div>
      <span className="sr-only">
        {gauge.says} It ran from {gauge.low_label} to {gauge.high_label} {gauge.caption}.
      </span>
    </div>
  );
}

const MEASURED = 'm-0 text-[11.5px] leading-snug text-fg-muted';

/** One layer's block. Each leaves the same room at the end of its first line, where the card's hide button sits
 * beside the first block: the days then line up under one another. */
function Block({
  legend,
  name,
  whose,
  dates,
  choosing,
  onChoosing,
  onChosen,
  tabs,
}: {
  legend: LayerLegend;
  name: string;
  /** Whose land a map of the land is of. */
  whose: ReactNode;
  /** For the map of the land: the days it can show. */
  dates: LandDay | null;
  choosing: boolean;
  onChoosing: (open: boolean) => void;
  onChosen: () => void;
  /** The other maps of this land. Before the small print, whose length differs from map to map: they keep their place under a finger. */
  tabs: ReactNode;
}) {
  const rich = legend.scale || legend.value || legend.gauge;
  const picture = pictured(legend);
  return (
    <section
      aria-label={legend.title}
      className="border-white/[0.07] not-first-of-type:mt-2.5 not-first-of-type:border-t not-first-of-type:pt-2.5"
    >
      <div className="flex items-baseline justify-between gap-2 pr-8 pointer-fine:pr-6">
        {whose ?? <span className="text-[12px] font-semibold text-fg">{name}</span>}
        {legend.when &&
          (dates ? (
            <DateButton
              when={legend.when}
              dates={dates}
              open={choosing}
              onPress={() => onChoosing(!choosing)}
              className="relative min-h-8 pointer-fine:min-h-5"
            />
          ) : (
            <span className="shrink-0 text-fg-muted tabular-nums">{legend.when}</span>
          ))}
      </div>
      {whose && <p className={MEASURED}>{name}</p>}
      {dates?.problem && (
        <div className="mt-1.5">
          <Trouble className="text-[12px]">{dates.problem}</Trouble>
        </div>
      )}
      {picture && (
        <>
          <Picture legend={picture} numbers />
          <div className="mt-1">
            <Word legend={legend} />
          </div>
        </>
      )}
      {!picture && legend.value && (
        <div className="mt-1.5">
          <Figure legend={legend} />
        </div>
      )}
      {!picture && legend.scale && <Scale legend={{ ...legend, scale: legend.scale }} />}
      {legend.gauge && <Gauge gauge={legend.gauge} color={legend.items?.[0]?.color ?? 'var(--color-kivu)'} />}
      {/* the figure and its colours stay where they are while a day is chosen: only they change */}
      {dates && choosing && <DateChoice dates={dates} onChosen={onChosen} />}
      {legend.use && !(dates && choosing) && (
        <p className={`m-0 text-[12.5px] leading-snug text-fg-soft ${picture ? 'mt-0.5' : 'mt-2'}`}>{legend.use}</p>
      )}
      {dates?.day && !choosing && (
        <button
          type="button"
          className="mt-1 min-h-11 cursor-pointer text-[12px] font-semibold text-caramel hover:underline pointer-fine:min-h-6"
          onClick={() => dates.choose(null)}
        >
          Back to the newest
        </button>
      )}
      {!choosing && tabs}
      {!rich && (
        <ul className="m-0 mt-1.5 flex list-none flex-col gap-1 p-0">
          {(legend.items ?? []).map((item) => (
            <li key={`${item.label} ${item.color}`} className="flex items-center gap-2">
              <span className="size-2.5 shrink-0 rounded-[3px]" style={{ backgroundColor: item.color }} />
              <span>
                {item.label}
                {item.range ? ` (${item.range})` : ''}
              </span>
            </li>
          ))}
        </ul>
      )}
      {legend.notes?.map((note) => (
        <p
          key={`${note.label} ${note.color ?? ''}`}
          className="m-0 mt-1.5 flex items-center gap-1.5 text-[10.5px] leading-snug text-fg-subtle"
        >
          {note.color && <span className="size-2 shrink-0 rounded-[2px]" style={{ backgroundColor: note.color }} />}
          {note.label}
        </p>
      ))}
    </section>
  );
}

/** The key put away, for a map with a figure: the figure, its colours and what to do with it stay on the map; a tap opens the rest.
 * `brief`: a phone with a sheet or a card over the lower half, where the farm needs the room: one line. */
function Headline({
  legend,
  name,
  whose,
  brief,
  dates,
}: {
  legend: LayerLegend;
  name: string;
  /** Whose land it is, said on the one line; over the whole headline it stands apart, as a way to other land. */
  whose: string | null;
  brief: boolean;
  dates: LandDay | null;
}) {
  const strip = legend.scale && <Strip legend={legend} colors={legend.scale.colors} />;
  const picture = pictured(legend);
  if (brief && picture)
    return (
      <span className="flex items-center gap-2.5">
        <LandGlyph of={picture.scene} colours={picture.scale.colors} at={readingAt(picture)} className="size-9" />
        <span className="min-w-0">
          {/* "Leaf water · NDMI": the first word is enough on one line */}
          <span className="flex text-[11.5px] leading-tight text-fg-muted">
            {whose && <span className="truncate font-semibold text-fg">{whose}</span>}
            <span className="shrink-0 whitespace-pre">
              {whose && ', '}
              {whose ? name.split(' · ')[0].toLowerCase() : name.split(' · ')[0]}
            </span>
          </span>
          <span className="flex flex-wrap items-baseline gap-x-2">
            <span className="text-[15px] font-semibold leading-tight text-fg">{legend.word}</span>
            <span className="text-[13px] leading-tight text-fg-soft tabular-nums">{legend.value}</span>
            {legend.when && (
              <span className={`text-[11.5px] leading-tight tabular-nums ${dates?.day ? 'font-semibold text-caramel' : 'text-fg-muted'}`}>
                {legend.when}
              </span>
            )}
          </span>
        </span>
      </span>
    );
  if (brief)
    return (
      <>
        <span className="flex items-baseline gap-2">
          {/* "Growth · NDVI": the first word is enough on one line */}
          <span className="shrink-0 text-[12px] font-semibold text-fg">{name.split(' · ')[0]}</span>
          <span className="text-[17px] font-semibold leading-none text-fg tabular-nums">{legend.value}</span>
          {dates?.day ? (
            <span className="min-w-0 truncate text-[12px] font-semibold text-caramel">{legend.when}</span>
          ) : (
            legend.value_note && <span className="min-w-0 truncate text-[12px] text-fg-soft">{legend.value_note}</span>
          )}
        </span>
        {strip}
      </>
    );
  return (
    <>
      {whose ? (
        <span className={MEASURED}>{name}</span>
      ) : (
        <span className="flex items-baseline justify-between gap-3">
          <span className="text-[12px] font-semibold text-fg">{name}</span>
          {/* where there are days to choose from, the date is a button of its own over this one */}
          {legend.when && !dates && <span className="text-[11.5px] text-fg-muted tabular-nums">{legend.when}</span>}
        </span>
      )}
      {picture ? (
        <>
          <Picture legend={picture} />
          <Word legend={legend} />
        </>
      ) : (
        <>
          <Figure legend={legend} />
          {strip}
        </>
      )}
      {legend.use && <span className={`text-[12.5px] leading-snug text-fg-soft ${picture ? '-mt-1' : ''}`}>{legend.use}</span>}
    </>
  );
}

const SIDEWAYS_PX = 500; // a phone held sideways is lower than this, one held upright is not

/** `over`: what covers the lower half of a phone's screen, by name: a tool's sheet, or the card of one thing on the map. `own`: one
 * field or parcel of a farm is open. The map of that farm then reads it, by its name, where it has a figure of its own; where it has
 * none the figure is the farm's, by the farm's name. On a phone the key leaves it the room. */
export function MapLegends({
  map,
  over = null,
  own = null,
  dates = null,
  lands = null,
}: {
  map: MLMap | null;
  over?: string | null;
  own?: OwnLand | null;
  /** The map of the land that shows, and the days it can show. */
  dates?: LandDay | null;
  /** What it takes to show another map of the same land from here. */
  lands?: Lands | null;
}) {
  const [onMap, setLegends] = useState<Shown[]>([]);
  // a chosen day speaks in place of the layer it covers
  const covered = onMap.some((legend) => legend.from === LAND_ON_A_DAY);
  const ofTheLand = (legend: Shown) => dates !== null && (legend.from === dates.layerId || legend.from === LAND_ON_A_DAY);
  /** The land a block's map is of: a farm by its drone photo, a parcel or a place by its code; undefined for any other layer. */
  const landOf = (legend: Shown) => {
    if (ofTheLand(legend)) return dates?.photo;
    const layer = lands?.map.layers.find((one) => one.id === legend.from);
    return layer && landLayer(layer)?.photo;
  };
  const thatDayOnFields = dates?.fields ? { fields: dates.fields, at: dates.fieldsAt ?? {} } : null;
  const its = dates && ownReading(own, dates.photo, dates.kind, thatDayOnFields);
  const read = (covered ? onMap.filter((legend) => legend.from !== dates?.layerId) : onMap).map((legend) =>
    its && ofTheLand(legend) ? { ...legend, ...asRead(legend, its, (dates?.day && own?.on_map?.[dates.kind]) || null) } : legend,
  );
  // The land that is spoken of comes first, in the same place whichever it is. For a moment after other land was turned to, the map still
  // draws the one before: its block stays there, by its own name, and the way to other land in it under the finger or the keys.
  const before = useRef<string | undefined>(undefined);
  const spokenOf = read.find(ofTheLand) ?? read.find((legend) => legend.from === before.current && landOf(legend));
  const legends = spokenOf ? [spokenOf, ...read.filter((legend) => legend !== spokenOf)] : read;
  useEffect(() => {
    before.current = spokenOf?.from === LAND_ON_A_DAY ? dates?.layerId : spokenOf?.from;
  });
  const land = own !== null;
  const [choosing, setChoosing] = useState(false);
  // on a phone the map is small: the key waits behind its button until it is asked for
  const [open, setOpen] = useState(() => typeof window === 'undefined' || window.innerWidth >= 1024);
  // Under a sheet or a card the whole key would hide the very thing that was opened: it is one line, until a reader opens
  // it there, and one line again for the next thing. Once nothing is over the map, or the window is wide again, it is as it was left.
  const [openThere, setOpenThere] = useState(false);
  const [lastOver, setLastOver] = useState(over);
  if (over !== lastOver) {
    setLastOver(over);
    setOpenThere(false);
  }
  const narrow = window.innerWidth < 1024;
  const underSheet = (over !== null || land) && narrow;
  const whole = underSheet ? openThere : open;
  // Putting the key away or bringing it back swaps one button for another: the keyboard's place goes with it.
  const byReader = useRef(false);
  const toggle = (next: boolean) => {
    byReader.current = true;
    if (underSheet) setOpenThere(next);
    else setOpen(next);
  };
  const takeFocus = (button: HTMLButtonElement | null) => {
    if (button && byReader.current) {
      byReader.current = false;
      button.focus();
    }
  };

  useEffect(() => {
    if (!map) return;
    const update = () => {
      // not isStyleLoaded: that waits for every tile, and the key would be behind the map a person sees
      if (!map.getStyle()) return;
      setLegends((prev) => {
        const next = visibleLegends(map);
        return JSON.stringify(prev) === JSON.stringify(next) ? prev : next;
      });
    };
    update();
    map.on('styledata', update);
    map.on('idle', update);
    return () => {
      map.off('styledata', update);
      map.off('idle', update);
    };
  }, [map]);

  // an open field has a phone's room to itself, and so has whatever is open on one held sideways, where a line more would lie
  // under it; but figures of an earlier day never stand without their day
  const noRoom = land || (over !== null && window.innerHeight < SIDEWAYS_PX);
  if (legends.length === 0 || (noRoom && narrow && !dates?.day)) return null;
  // Placed under the map's own column of buttons (zoom, north, outlines, hills, basemap: they end 214 px down) and in
  // line with it: 32 px higher, the last button lay over the card's corner and its hide button.

  // under the map's name on a phone, where the column of buttons leaves no room beside it
  // on a phone held sideways a sheet leaves no room under the map's name: an earlier day's line goes beside it (MapHeader gives way)
  const place =
    narrow && noRoom && !land
      ? 'top-3 right-[4.5rem]'
      : 'top-[5.25rem] left-3 max-w-[calc(100%-5.25rem)] lg:top-56 lg:right-2.5 lg:left-auto';
  const first = spokenOf?.value ? spokenOf : legends.find((legend) => legend.value);
  const brief = underSheet || shortPhone();
  // a slope has no days, and is one of the land's maps all the same
  const datesOf = (legend: Shown) => (dates && (dates.days?.days.length || dates.day) && ofTheLand(legend) ? dates : null);

  const earlier = legends.find((legend) => legend.from === LAND_ON_A_DAY);
  const drawn = earlier && pictured(earlier);
  const thatDay = drawn ? { word: drawn.word, figure: drawn.value, at: readingAt(drawn) } : null;
  // the other maps of the land that shows, under its own
  const tabs = lands && dates && !underSheet && legends.some((legend) => legend.scene) && (
    <LandTabs {...lands} photo={dates.photo} thatDay={thatDay} own={own} />
  );
  // whose land it is: the open field or parcel the figures are of, else the farm or the place, and of the one spoken of the way to others
  const whoseName = (legend: Shown) => {
    const photo = landOf(legend);
    if (!lands || !photo) return null;
    return its && own && ofTheLand(legend) ? own.name : landCalled(photo, lands.map.layers);
  };
  const whose = (legend: Shown) => {
    const [name, photo] = [whoseName(legend), landOf(legend)];
    if (!lands || !name || !photo) return null;
    if (legend !== spokenOf || (its && ofTheLand(legend)))
      return <span className="truncate text-[13px] font-semibold text-fg">{name}</span>;
    return <LandPicker photo={photo} layers={lands.map.layers} land={lands.land} map={map} drawn className="text-[13px]" />;
  };
  const nameOf = (legend: Shown) => measured(legend, landOf(legend));

  if (!whole && first) {
    const itsDates = datesOf(first);
    const named = whoseName(first);
    const openDates = () => {
      setChoosing(true);
      toggle(true);
    };
    const card = (
      <button
        type="button"
        aria-expanded={false}
        aria-label={[
          `Legend: ${named ? `${named}. ` : ''}${first.title}.`,
          `${[first.word, first.value].filter(Boolean).join(', ')}${first.value_note ? ` ${first.value_note}` : ''}.`,
          first.use,
        ]
          .filter(Boolean)
          .join(' ')}
        ref={takeFocus}
        onClick={() => {
          if (underSheet) setChoosing(false); // a calendar left open before is not what this asks for
          toggle(true);
        }}
        // the whole card opens it, its edge too: in one line its words are lower than a finger
        className="relative flex w-full cursor-pointer flex-col gap-1.5 text-left after:absolute after:-inset-x-3 after:-top-2.5 after:-bottom-1"
        style={{ fontFamily: PANEL_FONT }}
      >
        <Headline legend={first} name={nameOf(first)} whose={named} brief={brief} dates={itsDates} />
      </button>
    );
    return (
      <div className={`absolute ${place} z-[1]`} style={{ fontFamily: PANEL_FONT }}>
        <div
          className={`${brief || !first.scene ? 'w-64' : 'w-72'} max-w-full rounded-[14px] border border-white/10 bg-panel/95 px-3 py-2.5 shadow-[0_8px_24px_rgba(0,0,0,0.35)] backdrop-blur-md`}
        >
          {named && !brief && (
            <div className="relative z-[1] flex items-baseline justify-between gap-2 pb-0.5">
              {whose(first)}
              {itsDates && first.when ? (
                <DateButton
                  when={first.when}
                  dates={itsDates}
                  open={false}
                  onPress={openDates}
                  className="relative min-h-8 pointer-fine:min-h-5"
                />
              ) : (
                <span className="shrink-0 text-[11.5px] text-fg-muted tabular-nums">{first.when}</span>
              )}
            </div>
          )}
          {card}
          {tabs}
        </div>
        {itsDates && first.when && !brief && !named && (
          <DateButton
            when={first.when}
            dates={itsDates}
            open={false}
            onPress={openDates}
            className="absolute top-0 right-0 min-h-10 px-3"
          />
        )}
        {itsDates?.problem && (
          <div className="mt-1.5 max-w-64">
            <TroubleBox>{itsDates.problem}</TroubleBox>
          </div>
        )}
      </div>
    );
  }

  if (!whole) {
    return (
      <button
        type="button"
        aria-expanded={false}
        ref={takeFocus}
        onClick={() => toggle(true)}
        className="absolute top-56 right-2.5 z-[1] flex h-11 cursor-pointer pointer-fine:h-8 items-center gap-1.5 rounded-full border border-white/10 bg-panel/90 px-3 text-[12px] font-semibold text-fg-soft shadow-[0_8px_24px_rgba(0,0,0,0.35)] backdrop-blur-md hover:text-fg"
        style={{ fontFamily: PANEL_FONT }}
      >
        <Layers3 className="size-3.5" aria-hidden="true" />
        Legend
      </button>
    );
  }

  return (
    <div
      role="group"
      aria-label="Legend"
      className={`absolute ${place} z-[1] ${legends.some((legend) => legend.scene) ? 'w-72' : 'w-64'} rounded-[14px] border border-white/10 bg-panel/95 p-3 text-[11.5px] text-fg-soft shadow-[0_8px_24px_rgba(0,0,0,0.35)] backdrop-blur-md`}
      style={{ fontFamily: PANEL_FONT }}
    >
      <button
        type="button"
        aria-label="Hide the legend"
        title="Hide the legend"
        aria-expanded={true}
        ref={takeFocus}
        onClick={() => toggle(false)}
        className="absolute top-0 right-0 flex size-11 cursor-pointer items-center justify-center rounded-full text-fg-muted hover:bg-white/[0.08] hover:text-fg pointer-fine:top-2 pointer-fine:right-2 pointer-fine:size-6"
      >
        <ChevronUp className="size-3.5" aria-hidden="true" />
      </button>
      {legends.map((legend) => (
        // two layers may share a title (two photos seen the same day): what tells them apart is the whole key
        <Block
          key={legend === spokenOf ? 'land' : JSON.stringify(legend)}
          legend={legend}
          name={nameOf(legend)}
          whose={whose(legend)}
          dates={datesOf(legend)}
          choosing={choosing}
          onChosen={() => {
            if (!narrow) return;
            // the open key covers a phone's farm: it folds up, its date and figure stay, and the farm of that day is seen
            setChoosing(false);
            toggle(false);
          }}
          onChoosing={setChoosing}
          tabs={ofTheLand(legend) ? tabs : null}
        />
      ))}
    </div>
  );
}
