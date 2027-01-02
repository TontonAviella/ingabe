import { ChevronLeft, ChevronRight, Search } from 'lucide-react';
import type { Map as MLMap } from 'maplibre-gl';
import { type FormEvent, type ReactNode, useEffect, useMemo, useState } from 'react';
import { coveredBelow } from '@/components/MapDrawer';
import { ParcelFactsList, parcelName } from '@/components/ParcelCard';
import { LandRow } from '@/components/PlotList';
import { Trouble } from '@/components/Trouble';
import { useCardFocus } from '@/hooks/useCardFocus';
import type { FieldsKnown } from '@/hooks/useLandByParcel';
import { type LandWithFields, type OpenParcel, type ParcelsInView, parcelByNumber } from '@/hooks/useParcels';
import { hectares } from '@/lib/hectares';
import { PLAIN } from '@/lib/landButtons';
import type { ServerError } from '@/lib/serverError';

// Fields starts from the land: a parcel is found by its number, by a tap on the map or in the list, and the fields that lie on it
// stand under it. On a map without a drone photo there are no fields to list, and the parcels in view are listed themselves.

const LISTED = 12; // parcels in view, the largest first: a view can hold hundreds

/** Finds a parcel by its number anywhere in the country. */
function FindParcel({ onFound }: { onFound: (parcel: OpenParcel) => void }) {
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const find = (e: FormEvent) => {
    e.preventDefault();
    if (busy || !typed.trim()) return;
    setBusy(true);
    setProblem(null);
    parcelByNumber(typed.trim())
      .then(onFound, (error: ServerError) => setProblem(error.message))
      .finally(() => setBusy(false));
  };
  return (
    <form className="mx-1 flex flex-col gap-1.5" onSubmit={find}>
      <div className="flex items-center rounded-full border border-line bg-raised focus-within:border-caramel/60">
        <input
          className="h-11 min-w-0 flex-1 bg-transparent pl-4 text-[14px] text-fg tabular-nums outline-none placeholder:text-fg-muted pointer-fine:h-10"
          placeholder="Parcel number, like 3/01/11/04/1554"
          aria-label="Find a parcel by its number"
          autoComplete="off"
          value={typed}
          onChange={(e) => setTyped(e.target.value)}
        />
        <button
          type="submit"
          aria-label="Find it"
          title="Find it"
          disabled={busy || !typed.trim()}
          className="flex size-11 cursor-pointer pointer-fine:mr-1 pointer-fine:size-9 items-center justify-center rounded-full text-caramel hover:bg-white/5 disabled:cursor-default disabled:text-fg-muted"
        >
          <Search className="size-4" aria-hidden="true" />
        </button>
      </div>
      {problem && <Trouble>{problem}</Trouble>}
    </form>
  );
}

/** Whether a parcel is a row of the list itself (the photo's answers go by it), with the fields outlined on it under it. */
const isLand = (land: LandWithFields): boolean => land.fields.some(({ itself }) => itself);
/** The row stands in place of the heading once its panel has put it there: first, with the fields on it set in under it. */
const ITS_FIELDS =
  '[&>li:has([data-land^="Parcel_"])]:order-first [&:has([data-land^="Parcel_"])>li:not(:has([data-land^="Parcel_"]))]:pl-4';

/** The land that the fields under it lie on: quieter than they are, and the way to its card. */
function LandHeading({ land, onClick }: { land: LandWithFields; onClick: () => void }) {
  const looks = 'flex min-h-11 w-full items-center gap-1.5 px-2 text-left text-[12.5px] text-fg-muted tabular-nums pointer-fine:min-h-7';
  if (!land.upi) return <p className={`m-0 ${looks}`}>On no registered parcel</p>;
  return (
    <button
      type="button"
      data-land={land.upi}
      className={`${looks} cursor-pointer rounded-[8px] hover:bg-white/[0.06] hover:text-fg`}
      onClick={onClick}
    >
      <span className="font-semibold text-parcel">Parcel {land.number}</span>
      {land.size && <span>{land.size.split(' (')[0]}</span>}
      <ChevronRight className="ml-auto size-3.5" aria-hidden="true" />
    </button>
  );
}

/** Whether a parcel's number is on the part of the map that is seen: a phone's open sheet covers the rest. */
function inView(map: MLMap | null, { parcel }: OpenParcel): boolean {
  if (!map) return true;
  const { x, y } = map.project(parcel.properties.at);
  const { clientWidth, clientHeight } = map.getContainer();
  return x >= 0 && y >= 0 && x <= clientWidth && y <= clientHeight - coveredBelow();
}

/** What of the parcels is in view now: how many are farm land and how much that is together, or all of them where none is. */
function useLandInView(map: MLMap | null, seen: ParcelsInView) {
  const [moved, setMoved] = useState(0);
  useEffect(() => {
    if (!map) return;
    const onMove = () => setMoved((n) => n + 1);
    map.on('moveend', onMove);
    return () => {
      map.off('moveend', onMove);
    };
  }, [map]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: the view is asked for again after each move
  return useMemo(() => {
    const here = seen.parcels.filter((one) => inView(map, one));
    const farm = here.filter(({ parcel }) => parcel.properties.farm); // a town has none, and the city's map does not say
    const told = farm.length ? farm : here;
    const m2 = told.reduce((sum, { parcel }) => sum + (parcel.properties.area_m2 ?? 0), 0);
    const largest = [...told].sort((a, b) => (b.parcel.properties.area_m2 ?? 0) - (a.parcel.properties.area_m2 ?? 0));
    const kind = farm.length ? 'farm parcel' : 'parcel';
    return { count: told.length, kind, size: hectares(m2 / 10_000), largest: largest.slice(0, LISTED) };
  }, [map, seen.parcels, moved]);
}

/** Tells where the rows of a parcel's fields stand; the panel each field belongs to puts them there (lib/landPlaces.ts). */
export type SetPlace = (upi: string | null, element: HTMLElement | null) => void;

/** What the card says over the fields on it: that there is none only once every field's land is known. */
function fieldsOn(land: LandWithFields | undefined, known: FieldsKnown): string {
  if (land) return land.covered ? `Fields on it, covering ${land.covered}` : 'Fields on it';
  if (known === 'all') return 'No field on it yet.';
  return known === 'away' ? 'Its fields cannot be looked up just now.' : 'Looking for the fields on it…';
}

/** How many parcels are in view, and whether those are all. */
function inViewSaid({ count, kind, size }: ReturnType<typeof useLandInView>, seen: ParcelsInView): string {
  const counted = `${count.toLocaleString('en-US')} ${kind}${count === 1 ? '' : 's'} in view, ${size} together.`;
  if (seen.reading) return `At least ${counted} Reading the rest…`;
  if (seen.away) return `At least ${counted} The land register does not answer for the rest just now.`;
  return seen.cut ? `At least ${counted} Zoom in to see them all.` : `${counted} Tap one to open it.`;
}

function OneParcel({
  open,
  land,
  fieldsKnown,
  setPlace,
  onBack,
  onZoom,
  maps,
  children,
}: {
  open: OpenParcel;
  land: LandWithFields | undefined;
  fieldsKnown: FieldsKnown;
  setPlace: SetPlace;
  onBack: () => void;
  onZoom: () => void;
  maps?: ReactNode;
  children?: ReactNode;
}) {
  const heading = useCardFocus('land', open.parcel.properties.upi);
  const partly = (land?.fields ?? []).filter(({ most, part }) => part && (!most || !part.startsWith('nearly all')));
  return (
    <section aria-label={parcelName(open)} className="mx-1 flex flex-col gap-3 text-[13px] text-fg-soft">
      <button
        type="button"
        onClick={onBack}
        className="-mb-2 -ml-1 inline-flex min-h-11 cursor-pointer items-center gap-1 self-start rounded-full pr-3 text-[14px] font-semibold text-caramel hover:bg-white/5 pointer-fine:min-h-9"
      >
        <ChevronLeft className="size-5" aria-hidden="true" /> All land
      </button>
      <h3 ref={heading} tabIndex={-1} className="m-0 text-[20px] leading-snug font-semibold text-fg outline-none">
        {parcelName(open)}
      </h3>
      <ParcelFactsList open={open} maps={maps}>
        <div className="border-t border-white/[0.07] pt-2">
          <p className="m-0 text-fg-muted">{fieldsOn(land, fieldsKnown)}</p>
          <ul ref={(element) => setPlace(open.parcel.properties.upi, element)} className="-mx-2 my-0 flex list-none flex-col p-0" />
          {partly.length > 0 && (
            <p className="m-0 mt-1 text-[12px] leading-snug text-fg-muted">
              {partly.map(({ name, part }) => `${name}: ${part?.replace(' of the field', '')} of it is here`).join('. ')}.
            </p>
          )}
        </div>
      </ParcelFactsList>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={PLAIN} onClick={onZoom}>
          Zoom to it
        </button>
        {children}
      </div>
    </section>
  );
}

export function LandByParcel({
  map,
  seen,
  on,
  open,
  onOpen,
  lands,
  fieldsKnown,
  setPlace,
  onZoom,
  hidden,
  maps,
}: {
  map: MLMap | null;
  seen: ParcelsInView;
  /** Whether the parcels are on the map (Layers). */
  on: boolean;
  open: OpenParcel | null;
  onOpen: (parcel: OpenParcel | null) => void;
  /** The parcels that the listed fields lie on, as far as that is known; empty where there is no field. */
  lands: LandWithFields[];
  fieldsKnown: FieldsKnown;
  setPlace: SetPlace;
  onZoom: (land: GeoJSON.Geometry) => void;
  /** A field's own card, or its line being drawn, has the panel. */
  hidden: boolean;
  /** The way from the open parcel to its own maps from the satellite. */
  maps?: ReactNode;
}) {
  const listed = useLandInView(map, seen);
  const [problem, setProblem] = useState<string | null>(null);
  const goTo = (parcel: OpenParcel) => {
    onOpen(parcel);
    onZoom(parcel.parcel.geometry);
  };
  if (hidden) return null;
  // the photo's answers go by these parcels: each is a row itself, and how many there are is said with them. Until that is known
  // nothing is counted here, or a second count shows for a moment
  const counted = fieldsKnown !== 'reading' && !lands.some(isLand);
  if (open) {
    const { upi } = open.parcel.properties;
    return (
      <OneParcel
        key={upi}
        open={open}
        land={lands.find((land) => land.upi === upi)}
        fieldsKnown={fieldsKnown}
        setPlace={setPlace}
        onBack={() => onOpen(null)}
        onZoom={() => onZoom(open.parcel.geometry)}
        maps={maps}
      />
    );
  }
  const openLand = (upi: string) => {
    setProblem(null);
    const here = seen.parcels.find(({ parcel }) => parcel.properties.upi === upi);
    if (here) goTo(here);
    else parcelByNumber(upi).then(goTo, (error: ServerError) => setProblem(error.message));
  };
  return (
    <>
      <div className="order-first flex flex-col gap-2">
        <FindParcel onFound={goTo} />
        {on && counted && (
          <p className="mx-1 my-0 text-[13px] leading-snug text-fg-muted">
            {!seen.close
              ? 'Zoom in to see the registered parcels.'
              : listed.count > 0
                ? inViewSaid(listed, seen)
                : seen.away
                  ? 'The land register is not answering just now.'
                  : seen.reading
                    ? 'Reading the land register…'
                    : seen.cut
                      ? 'No registered parcels around the middle of the map.'
                      : 'No registered parcels here.'}
          </p>
        )}
        {problem && <Trouble>{problem}</Trouble>}
      </div>
      <div className="order-last flex flex-col gap-1">
        {lands.map((land) => (
          // a parcel none of whose fields is in the list now has no place in it either
          <section
            key={land.upi ?? 'none'}
            aria-label={land.upi ? `Parcel ${land.number}` : 'On no registered parcel'}
            className="mx-1 border-t border-white/[0.07] pt-1 not-has-[li]:hidden"
          >
            <div className="-mx-2 has-[+ul_[data-land^='Parcel_']]:hidden">
              <LandHeading land={land} onClick={() => land.upi && openLand(land.upi)} />
            </div>
            <ul ref={(element) => setPlace(land.upi, element)} className={`-mx-2 my-0 flex list-none flex-col p-0 ${ITS_FIELDS}`} />
          </section>
        ))}
        {on && fieldsKnown === 'all' && lands.length === 0 && listed.largest.length > 0 && (
          <ul aria-label="Parcels in view, the largest first" className="mx-1 my-0 flex list-none flex-col p-0">
            {listed.largest.map((one) => (
              <li key={one.parcel.properties.upi} className="-mx-2">
                <LandRow
                  name={parcelName(one)}
                  called={one.parcel.properties.upi}
                  more={one.parcel.properties.village && `${one.parcel.properties.village} village`}
                  size={one.parcel.properties.size?.split(' (')[0] ?? ''}
                  lit={false}
                  onClick={() => goTo(one)}
                />
              </li>
            ))}
          </ul>
        )}
      </div>
    </>
  );
}
