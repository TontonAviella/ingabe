import { useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronUp } from 'lucide-react';
import type { MapMouseEvent, Map as MLMap } from 'maplibre-gl';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  type Corner,
  type FieldPreparing,
  type KeptOutline,
  measureMovedLine,
  outlinesFor,
  type Tap,
  type TapOutline,
  type TurnDownReason,
  turnDown,
  useCountChecked,
  useFieldTapState,
  useKeepOutline,
  useNameCrops,
  useNameField,
  useRemoveOutline,
} from '@/hooks/useFieldTaps';
import { handles, useLineMove } from '@/hooks/useLineMove';
import { outlineFill, useOutlines } from '@/hooks/useOutlines';
import { boundsOf } from '@/lib/outlineBounds';
import type { ServerError } from '@/lib/serverError';
import type { MapLayer } from '@/lib/types';
import { CountCheck } from './CountCheck';
import { CropPicker } from './CropPicker';
import { FieldFlights } from './FieldFlights';
import { FieldRecords } from './FieldRecords';
import { drawerPadding, useInDrawer } from './MapDrawer';
import { MyCrop } from './MyCrop';

// Tap a field on a prepared drone photo: up to three outlines come back, the reader picks one, may correct it
// ("this part too" / "not this part"), goes back a step if a correction made it worse, and keeps it. Every outline,
// area and limit comes from the server; this component draws them and sends taps.

const SOURCE = 'field-taps';
const CHOICE_COLOURS = ['#f5a524', '#38bdf8', '#f472b6'];
const KEPT_COLOUR = '#ffffff';
const SELECTED_COLOUR = '#f5a524';
const CHOICE_NAMES = ['A', 'B', 'C'];
const FOLDED_KEY = 'ingabe.fieldTapsFolded';

/** One step of the work on a field: the taps so far and what the server drew for them. */
interface Step {
  taps: Tap[];
  outlines: TapOutline[];
  leftOut: number; // first-tap choices not offered: they ran along the edge of what was read here
}

// off: closed. first: waiting for the first tap, or showing its three outlines. review: one outline picked.
// add / remove: waiting for a correcting tap. move: the reader pulls the line of the picked outline.
type Mode = 'off' | 'first' | 'review' | 'add' | 'remove' | 'move';

// An area in the unit and to the digits the outline supports: square metres for small fields (a hectare figure with
// two decimals would print "0.00 ha" for a real 40 m² field), to the nearest 10 m² once there are 100 of them.
const ha = (value: number) => {
  if (value >= 1) return `${value.toFixed(1)} ha`;
  if (value >= 0.05) return `${value.toFixed(2)} ha`;
  const m2 = value * 10_000;
  if (m2 < 10) return 'under 10 m²';
  return `${m2 >= 100 ? Math.round(m2 / 10) * 10 : Math.round(m2)} m²`;
};
// Green cover in whole per cent: the test put a typical field within about 3 points, so a decimal would claim more.
// Empty when it was not measured (yet): the reason, if any, is shown on its own line.
const coverText = (field: KeptOutline) =>
  typeof field.green_cover?.share === 'number' ? `green cover ${Math.round(field.green_cover.share * 100)}%` : '';
// 44 px tall under a finger, 36 px with a mouse
/** A kept field's name while the server's wording of it is not at hand: the same words (field_facts.name). */
const fieldName = (k: KeptOutline) => (k.name ? `${k.name} · field ${k.number}` : `Field ${k.number}`);

const link = 'inline-flex min-h-11 cursor-pointer items-center px-2 text-[12.5px] text-fg-soft underline sm:min-h-9';

const closed = (ring: Corner[]): GeoJSON.Polygon => ({ type: 'Polygon', coordinates: [[...ring, ring[0]]] });

const FIELD_MAX_ZOOM = 20; // a small field tapped in the list is shown this close at most

function features(
  steps: Step[],
  pick: number | null,
  kept: KeptOutline[],
  ring: Corner[] | null = null,
  moving = false,
  selected: string | null = null,
): GeoJSON.FeatureCollection {
  const out: GeoJSON.Feature[] = kept.flatMap((k) => [
    {
      type: 'Feature' as const,
      geometry: k.geometry,
      properties: { id: k.id, colour: k.id === selected ? SELECTED_COLOUR : KEPT_COLOUR, width: k.id === selected ? 4 : 2 },
    },
    {
      type: 'Feature' as const,
      geometry: { type: 'Point' as const, coordinates: k.centre },
      // "Field 1", never a bare number: Ingabe's own plots carry those, and Plot 1 is another piece of land
      properties: { kind: 'label', label: k.name ?? `Field ${k.number}` },
    },
  ]);
  const step = steps.at(-1);
  if (step) {
    step.outlines.forEach((o, i) => {
      if (pick !== null && o.choice !== pick) return;
      const geometry = ring && pick !== null ? closed(ring) : o.geometry;
      out.push({ type: 'Feature', geometry, properties: { colour: CHOICE_COLOURS[i], width: ring && moving ? 5 : 3 } });
      if (ring && moving && pick !== null)
        for (const corner of handles(ring))
          out.push({
            type: 'Feature',
            geometry: { type: 'Point', coordinates: corner },
            properties: { kind: 'corner', colour: CHOICE_COLOURS[i] },
          });
    });
    for (const t of step.taps) {
      out.push({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [t.lon, t.lat] },
        properties: { kind: 'tap', colour: t.add ? '#22c55e' : '#ef4444' },
      });
      // not by colour alone: "this part too" carries a plus, "not this part" a minus
      out.push({
        type: 'Feature',
        geometry: { type: 'Point', coordinates: [t.lon, t.lat] },
        properties: { kind: 'label', label: t.add ? '+' : '−' },
      });
    }
  }
  return { type: 'FeatureCollection', features: out };
}

/** The photo is being made ready for outlines: the server does it by itself, so the reader only needs to know how far. */
function Preparing({ state, parts_done, parts, minutes_left }: FieldPreparing) {
  const said = {
    waiting: 'Waiting to prepare your fields: another map is being prepared first.',
    running: 'Preparing your fields. You can tap a field as soon as this is done.',
    failed: 'Preparing the fields on this map did not work. Ingabe tries again by itself.',
    gave_up: 'Fields cannot be outlined on this map: preparing it did not work.',
  }[state];
  return (
    <div className="flex flex-col gap-2 px-1 text-[14px] leading-snug text-fg-soft">
      {/* Only the sentence is announced: the numbers change every few seconds. */}
      <p role="status" className="m-0">
        {said}
      </p>
      {state === 'running' && (
        <>
          <progress
            className="h-1.5 w-full appearance-none overflow-hidden rounded-full border-0 bg-raised [&::-moz-progress-bar]:bg-caramel [&::-webkit-progress-bar]:bg-raised [&::-webkit-progress-value]:bg-caramel"
            value={parts_done}
            max={parts}
            aria-label="Fields prepared"
          />
          <p className="m-0 tabular-nums">
            {Math.round((100 * parts_done) / Math.max(parts, 1))}% done{minutes_left !== null && `, about ${minutes_left} min left`}
          </p>
        </>
      )}
    </div>
  );
}

export function FieldTaps({
  map,
  layers,
  hiddenLayerIDs,
  onTapping,
  onBusy,
  onPicked,
  onAskSage,
  answerOnPhoto = false,
}: {
  map: MLMap | null;
  layers: MapLayer[];
  hiddenLayerIDs: string[];
  /** Told true while the panel is open, so other map cards can stay out of the way of the taps. */
  onTapping?: (tapping: boolean) => void;
  /** Told whether a field is picked or being outlined: the map's drawer then shows this panel. */
  onBusy?: (busy: boolean) => void;
  /** Told the picked field, for the map's question box: its name, and the words that tell Sage which field is asked about. */
  onPicked?: (field: { name: string; about: string } | null) => void;
  /** Sends a question to Sage on this map. */
  onAskSage?: (prompt: string) => void;
  /** An answer is drawn on the photo: the kept fields step aside, so its plots are the only ones there. */
  answerOnPhoto?: boolean;
}) {
  const inDrawer = useInDrawer();
  const photo = useMemo(() => layers.find((l) => l.type === 'raster' && !hiddenLayerIDs.includes(l.id)) ?? null, [layers, hiddenLayerIDs]);
  const layerId = photo?.id ?? null;
  const state = useFieldTapState(layerId);
  const keep = useKeepOutline(layerId);
  const remove = useRemoveOutline(layerId);
  const rename = useNameField(layerId);
  const nameCrops = useNameCrops(layerId);
  const [mode, setMode] = useState<Mode>('off');
  const [steps, setSteps] = useState<Step[]>([]);
  const [pick, setPick] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [listed, setListed] = useState(false);
  // The kept field the reader clicked: its number and size show, and a question about it can go to Sage.
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [question, setQuestion] = useState('');
  const [removing, setRemoving] = useState(false); // "Remove Field 7?" is showing
  const [naming, setNaming] = useState<string | null>(null); // the name being typed for the picked field
  const [growing, setGrowing] = useState(false); // saying what grows in the picked field
  const [cropping, setCropping] = useState(false); // the reader is tapping their crop in the picked field
  const [checking, setChecking] = useState(false); // the reader is checking the plant count in the picked field
  const [slow, setSlow] = useState(false); // an answer is taking over a second: say what is happening
  // The panel folded to its one line of buttons, so it covers less of the photo; the reader's choice is remembered.
  const [folded, setFoldedState] = useState(() => {
    try {
      return localStorage.getItem(FOLDED_KEY) === '1';
    } catch {
      return false;
    }
  });
  const setFolded = (next: boolean) => {
    setFoldedState(next);
    try {
      localStorage.setItem(FOLDED_KEY, next ? '1' : '0');
    } catch {
      // a browser that refuses storage still folds for this visit
    }
  };
  // Each start-again makes earlier answers stale: one that arrives late is dropped, not shown.
  const round = useRef(0);

  const prepared = !!state.data?.prepared;
  const kept = state.data?.kept ?? [];
  const step = steps.at(-1) ?? null;
  const corrections = step ? step.taps.length - 1 : 0;
  const selected = mode === 'off' ? (kept.find((k) => k.id === selectedId) ?? null) : null;
  const checked = useCountChecked(layerId, selected?.id ?? null);
  const client = useQueryClient();
  // The picked outline's line, once the reader starts moving it; the spot first tapped stays inside.
  const firstTap = step?.taps[0] ?? null;
  const measure = useMemo(
    () => (layerId && firstTap ? (corners: Corner[]) => measureMovedLine(layerId, firstTap, corners) : null),
    [layerId, firstTap],
  );
  const line = useLineMove({ map, on: mode === 'move', keep: firstTap, measure, say: setProblem });
  const { ring, area: ringArea, drop: dropLine } = line;
  const shown =
    mode === 'off' ? features([], null, kept, null, false, selected?.id ?? null) : features(steps, pick, kept, ring, mode === 'move');
  useOutlines(map, SOURCE, prepared && !(answerOnPhoto && mode === 'off' && !selected) ? shown : null);

  const startAgain = useCallback(
    (next: Mode) => {
      round.current += 1;
      dropLine();
      setSteps([]);
      setPick(null);
      setProblem(null);
      setMode(next);
    },
    [dropLine],
  );

  // biome-ignore lint/correctness/useExhaustiveDependencies: a new photo starts from nothing
  useEffect(() => startAgain('off'), [layerId, startAgain]);

  // A tap that was answered and not kept is told to the server; a failure to tell it is shown, never hidden.
  const record = useCallback(
    (taps: Tap[], chosen: number | null, reason: TurnDownReason) => {
      if (!layerId) return;
      turnDown(layerId, taps, chosen, reason).catch((error: ServerError) => setProblem(`Not recorded: ${error.message}`));
    },
    [layerId],
  );

  const ask = useCallback(
    async (taps: Tap[], chosen: number | null) => {
      if (!layerId) return;
      setBusy(true);
      setProblem(null);
      const waiting = setTimeout(() => setSlow(true), 1200);
      const asked = round.current;
      try {
        const { outlines, left_out } = await outlinesFor(layerId, taps, chosen);
        const leftOut = left_out ?? 0;
        if (asked !== round.current) return; // the reader closed or started again while this was on its way
        if (outlines.length === 0) {
          if (taps.length === 1) record(taps, null, 'no_outline');
          setProblem(
            taps.length === 1
              ? 'No outline found under that tap. Tap the field again.'
              : 'That correction left no outline. Go back a step.',
          );
          if (taps.length === 1) return;
        }
        setSteps((before) => (taps.length === 1 ? [{ taps, outlines, leftOut }] : [...before, { taps, outlines, leftOut }]));
        setMode(taps.length === 1 ? 'first' : 'review');
      } catch (error) {
        if (asked === round.current) setProblem((error as ServerError).message);
      } finally {
        clearTimeout(waiting);
        setSlow(false);
        setBusy(false);
      }
    },
    [layerId, record],
  );

  // Taps on the map while a tap is being asked for.
  useEffect(() => {
    if (!map || mode === 'off' || mode === 'review' || mode === 'move' || busy) return;
    if (mode === 'first' && step) return; // three outlines are showing: the reader picks one first
    const onClick = (e: MapMouseEvent) => {
      const tap: Tap = { lon: e.lngLat.lng, lat: e.lngLat.lat, add: mode !== 'remove' };
      void ask(mode === 'first' ? [tap] : [...(step?.taps ?? []), tap], mode === 'first' ? null : pick);
    };
    map.on('click', onClick);
    map.getCanvas().style.cursor = 'crosshair';
    return () => {
      map.off('click', onClick);
      map.getCanvas().style.cursor = '';
    };
  }, [map, mode, busy, step, pick, ask]);

  // With the panel closed, a click on a kept field picks it; a click anywhere else lets it go.
  useEffect(() => {
    if (!map || mode !== 'off' || !prepared || cropping || checking) return; // while the crop is tapped, a click is a tap
    const onClick = (e: MapMouseEvent) => {
      const hit = map.queryRenderedFeatures(e.point, { layers: [outlineFill(SOURCE)] }).find((f) => f.properties?.id);
      setSelectedId(hit ? String(hit.properties.id) : null);
      setQuestion('');
      setRemoving(false);
      setNaming(null);
      setGrowing(false);
    };
    map.on('click', onClick);
    return () => {
      map.off('click', onClick);
    };
  }, [map, mode, prepared, cropping, checking]);

  const open = mode !== 'off' && !!layerId && prepared;
  const counting = (cropping || checking) && !!selected;
  // biome-ignore lint/correctness/useExhaustiveDependencies: another field, or none, ends the crop taps
  useEffect(() => {
    setCropping(false);
    setChecking(false);
  }, [selectedId, mode]);
  useEffect(() => {
    onTapping?.(open || counting);
    return () => onTapping?.(false);
  }, [open, counting, onTapping]);

  const inUse = mode !== 'off' || !!selectedId;
  useEffect(() => {
    onBusy?.(inUse);
    return () => onBusy?.(false);
  }, [inUse, onBusy]);

  const pickedName = selected ? fieldName(selected) : null;
  const pickedAbout =
    selected &&
    `About Field ${selected.number}, a field I outlined myself on the drone photo "${photo?.name ?? ''}" (not a plot Ingabe found; Field ${selected.number} of my outlined fields: ${ha(selected.area_ha)}${coverText(selected) ? `, ${coverText(selected)}` : ''}, centred at latitude ${selected.centre[1]}, longitude ${selected.centre[0]}):`;
  useEffect(() => {
    onPicked?.(pickedName && pickedAbout ? { name: pickedName, about: pickedAbout } : null);
    return () => onPicked?.(null);
  }, [pickedName, pickedAbout, onPicked]);

  if (layerId && state.data?.preparing) return <Preparing {...state.data.preparing} />;
  if (!layerId || !prepared) return null;

  /** Leave the field being outlined without keeping it. */
  const giveUp = (reason: TurnDownReason, next: Mode) => {
    if (step) record(step.taps, pick, reason);
    startAgain(next);
  };

  const back = () => {
    setProblem(null);
    if (ring) {
      // the hand-moved line goes first: back to the outline as the model drew it
      dropLine();
      setMode('review');
      return;
    }
    if (steps.length > 1) setSteps(steps.slice(0, -1));
    else setPick(null);
    setMode(steps.length > 1 ? 'review' : 'first');
  };

  const button = 'min-h-11 px-3 rounded-[12px] text-[13px] font-semibold cursor-pointer disabled:opacity-50 sm:min-h-9';
  const plain = `${button} bg-raised text-fg hover:bg-line`;
  const strong = `${button} bg-caramel text-panel hover:bg-caramel-hi`;
  const picked = pick !== null ? (step?.outlines.find((o) => o.choice === pick) ?? null) : null;
  const canCorrect = corrections < (state.data?.max_corrections ?? 0);
  // Idle (nothing being outlined, no field picked) the panel is one small row at the bottom left, clear of the
  // bottom centre where Sage's answer shows, and above it where a narrow screen makes the answer reach the corner
  // (like "Hide panels"): an answer on screen must never cover "Outline a field".
  const docked = mode === 'off' && !selected;
  // What is known of the picked field, each on its own line; until 2026-12-21 it was one long line of small letters.
  const known: { label: string; value?: string | null; note?: string | null }[] = selected
    ? [
        { label: 'Size', value: `${selected.facts?.area_said ?? ha(selected.area_ha)}${selected.by_hand ? ', outlined by hand' : ''}` },
        {
          label: 'Plants',
          value: selected.facts?.plants_said ?? (state.data?.plants_counting ? 'being counted…' : null),
          note: state.data?.counts_by_itself && selected.facts?.plants_said && !selected.facts.no_number ? 'Counted from the photo' : null,
        },
        { label: 'Crop', value: selected.facts?.crops_said },
        {
          label: 'Green cover',
          value: typeof selected.green_cover?.share === 'number' ? `${Math.round(selected.green_cover.share * 100)}%` : null,
          note: selected.green_cover?.why_not,
        },
        { label: 'Health', value: selected.facts?.health_said, note: selected.facts?.health_note },
        { label: 'Warmth', value: selected.facts?.temperature_said, note: selected.facts?.temperature_note },
        { label: 'Satellite', note: selected.facts?.satellite_note },
      ].filter((fact) => fact.value || fact.note)
    : [];

  return (
    <div
      className={
        inDrawer
          ? 'flex w-full flex-col gap-2 px-1 text-fg'
          : `absolute flex flex-col gap-2 rounded-[18px] border border-caramel/30 bg-panel p-3 text-fg shadow-lg ${
              docked
                ? 'z-40 bottom-36 left-4 w-[min(92vw,340px)]'
                : `z-30 bottom-28 left-1/2 -translate-x-1/2 ${open ? 'w-[min(92vw,460px)]' : 'w-[min(92vw,340px)]'}`
            }`
      }
      data-docked={docked}
    >
      {selected && cropping && layerId && <MyCrop map={map} layerId={layerId} field={selected} onClose={() => setCropping(false)} />}
      {selected && checking && !cropping && layerId && (
        <CountCheck
          map={map}
          layerId={layerId}
          field={selected}
          onSaved={() => {
            // a check is a fact of the field: the field's row, the question cards and their answers all carry it
            for (const key of ['field-count-check', 'field-taps', 'drone-cards', 'drone-card-answer'])
              void client.invalidateQueries({ queryKey: [key, layerId] });
          }}
          onClose={() => setChecking(false)}
        />
      )}
      {selected && !counting && (
        <div className="flex flex-col gap-2">
          <div className="flex items-start justify-between gap-3">
            <h3 className="m-0 pt-1.5 text-[17px] leading-snug font-semibold">{selected.facts?.name ?? fieldName(selected)}</h3>
            {!removing && naming === null && (
              <span className="flex shrink-0">
                <button type="button" className={link} onClick={() => setNaming(selected.name ?? '')}>
                  {selected.name ? 'Rename' : 'Name'}
                </button>
                <button type="button" className={link} onClick={() => setRemoving(true)}>
                  Remove
                </button>
              </span>
            )}
          </div>
          {naming !== null && (
            <form
              className="flex flex-wrap items-center gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (rename.isPending) return;
                rename.mutate(
                  { id: selected.id, name: naming },
                  {
                    onSuccess: () => {
                      setNaming(null);
                      setProblem(null);
                    },
                    onError: (err) => setProblem(err.message),
                  },
                );
              }}
            >
              <input
                className="min-h-11 flex-1 rounded-[12px] border border-white/10 bg-raised px-3 text-[13px] text-fg sm:min-h-9"
                placeholder="Your own name for this field, e.g. Block A"
                aria-label={`Your own name for Field ${selected.number}`}
                maxLength={40}
                value={naming}
                onChange={(e) => setNaming(e.target.value)}
              />
              <button type="submit" className={strong} disabled={rename.isPending}>
                Save
              </button>
              <button
                type="button"
                className={plain}
                onClick={() => {
                  setNaming(null);
                  setProblem(null);
                }}
              >
                Cancel
              </button>
              <span className="basis-full text-[12px] text-fg-muted">
                It stays Field {selected.number} too. A document that uses this name is offered for this field, not linked by itself.
              </span>
            </form>
          )}
          <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-[14px] leading-snug">
            {known.map(({ label, value, note }) => (
              <div key={label} className="contents">
                <dt className="text-fg-muted">{label}</dt>
                <dd className="m-0">
                  {value && <span className="font-semibold">{value}</span>}
                  {note && <span className="block text-[12px] text-fg-muted">{note}</span>}
                </dd>
              </div>
            ))}
          </dl>
          {growing && !removing && naming === null && (
            <CropPicker
              key={selected.id}
              where={`Field ${selected.number}`}
              options={state.data?.crop_options ?? []}
              most={state.data?.max_crops ?? 1}
              named={selected.facts?.crops ?? []}
              saving={nameCrops.isPending}
              onCancel={() => setGrowing(false)}
              onSave={(crops) =>
                nameCrops.mutate(
                  { id: selected.id, crops },
                  {
                    onSuccess: () => {
                      setGrowing(false);
                      setProblem(null);
                    },
                    onError: (e) => setProblem(e.message),
                  },
                )
              }
            />
          )}
          {layerId && !removing && naming === null && (
            <FieldFlights
              layerId={layerId}
              flights={selected.facts?.flights ?? []}
              flownOn={state.data?.flown_on ?? null}
              fileDay={state.data?.file_day ?? null}
              note={state.data?.flights_note}
              notToldApart={state.data?.photos_not_told_apart}
            />
          )}
          {removing && (
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[13px]">Remove Field {selected.number}? Its number will not be used again.</span>
              <button
                type="button"
                className={plain}
                disabled={remove.isPending}
                onClick={() =>
                  remove.mutate(selected.id, {
                    onSuccess: () => {
                      setSelectedId(null);
                      setRemoving(false);
                      setProblem(null);
                    },
                    onError: (e) => setProblem(e.message),
                  })
                }
              >
                Remove
              </button>
              <button type="button" className={strong} onClick={() => setRemoving(false)}>
                Keep
              </button>
            </div>
          )}
          {problem && (
            <p role="alert" className="m-0 text-[13px] text-caramel-hi">
              {problem}
            </p>
          )}
          {!removing && (
            <div className="flex flex-col gap-2">
              {checked.data?.checked && <p className="m-0 text-[12.5px] text-fg-soft">{checked.data.checked.said}</p>}
              {layerId && <FieldRecords key={selected.id} layerId={layerId} field={selected} />}
              <div className="flex flex-wrap gap-2">
                {!growing && !!state.data?.crop_options?.length && (
                  <button type="button" className={plain} onClick={() => setGrowing(true)}>
                    {selected.facts?.crops_said ? 'Change the crops' : 'What grows here?'}
                  </button>
                )}
                {!state.data?.counts_by_itself && (
                  <>
                    <button type="button" className={plain} onClick={() => setCropping(true)}>
                      Count my crop
                    </button>
                    <button type="button" className={plain} onClick={() => setChecking(true)}>
                      Check the count
                    </button>
                  </>
                )}
              </div>
            </div>
          )}
          {onAskSage && (
            // on a wide screen the map's own question box asks about the picked field; on a phone the drawer covers it
            <form
              className={`flex gap-2 ${inDrawer ? 'lg:hidden' : ''}`}
              onSubmit={(e) => {
                e.preventDefault();
                const asked = question.trim();
                if (!asked) return;
                onAskSage(`${pickedAbout} ${asked}`);
                setQuestion('');
              }}
            >
              <input
                className="min-h-11 sm:min-h-9 flex-1 rounded-[12px] border border-white/10 bg-raised px-3 text-[13px] text-fg"
                placeholder={`Ask Sage about Field ${selected.number}…`}
                aria-label={`Ask Sage about Field ${selected.number}`}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
              />
              <button type="submit" className={strong} disabled={!question.trim()}>
                Ask
              </button>
            </form>
          )}
        </div>
      )}
      {counting ? null : mode === 'off' ? (
        <div className={`flex items-center justify-between gap-3 ${inDrawer && selected ? 'border-t border-line pt-3' : ''}`}>
          {inDrawer ? (
            <h3 className="m-0 text-[15px] font-semibold">Your fields</h3>
          ) : kept.length ? (
            <button
              type="button"
              className="inline-flex min-h-11 sm:min-h-9 cursor-pointer items-center text-[13px] text-fg-soft underline"
              onClick={() => setListed(!listed)}
            >
              {kept.length} field{kept.length === 1 ? '' : 's'} outlined · {listed ? 'hide' : 'show'}
            </button>
          ) : (
            <span className="text-[13px] text-fg-soft">Outline a field by tapping it</span>
          )}
          <button type="button" className={strong} onClick={() => startAgain('first')}>
            Outline a field
          </button>
        </div>
      ) : (
        <>
          <div className="flex items-start justify-between gap-2">
            <p role="status" aria-live="polite" className="m-0 text-[14px] font-semibold">
              {busy
                ? slow
                  ? 'Getting the outline ready. The first tap after a restart can take about 10 seconds.'
                  : 'Working…'
                : !step
                  ? 'Tap inside the field.'
                  : pick === null
                    ? 'Which outline is your field?'
                    : mode === 'add'
                      ? 'Tap a part of the field the outline missed.'
                      : mode === 'remove'
                        ? 'Tap a part the outline should not cover.'
                        : mode === 'move'
                          ? 'Drag a dot to the true corner. Drag the line itself to add a corner.'
                          : ring
                            ? `Your field: ${ringArea === null ? 'not an outline' : ha(ringArea)} · line moved by hand`
                            : `Your field: ${picked ? ha(picked.area_ha) : 'no outline'}`}
            </p>
            <button
              type="button"
              className="-mr-1 -mt-1 inline-flex min-h-11 min-w-11 shrink-0 cursor-pointer items-center justify-center rounded-[10px] text-fg-soft hover:bg-raised sm:min-h-9 sm:min-w-9"
              aria-label={folded ? 'Show the whole panel' : 'Fold the panel'}
              aria-expanded={!folded}
              title={folded ? 'Show the whole panel' : 'Fold the panel, to see more of the photo'}
              onClick={() => setFolded(!folded)}
            >
              {folded ? <ChevronUp className="size-4" /> : <ChevronDown className="size-4" />}
            </button>
          </div>
          {step && pick === null && (
            <div className="flex flex-wrap gap-2">
              {step.outlines.map((o, i) => (
                <button
                  key={o.choice}
                  type="button"
                  className={plain}
                  style={{ borderBottom: `3px solid ${CHOICE_COLOURS[i]}` }}
                  onClick={() => {
                    setPick(o.choice);
                    setMode('review');
                  }}
                >
                  {CHOICE_NAMES[i]} · {ha(o.area_ha)}
                </button>
              ))}
              <button type="button" className={plain} onClick={() => giveUp('none_of_these', 'first')}>
                None of these
              </button>
              {step.leftOut > 0 && !folded && (
                <p className="m-0 w-full text-[12px] text-fg-muted">
                  {step.leftOut === 1 ? 'A larger outline was' : `${step.leftOut} larger outlines were`} left out for running past the edge
                  of what was read here. On the test photo such outlines were almost never a single field.
                </p>
              )}
            </div>
          )}
          {step && pick !== null && mode === 'move' && (
            <div className="flex flex-wrap items-center gap-2">
              <button type="button" className={strong} onClick={() => setMode('review')}>
                Done
              </button>
              <button type="button" className={plain} disabled={!line.canUndo} onClick={line.undoLast}>
                Undo last
              </button>
              <button type="button" className={plain} onClick={back}>
                Undo all
              </button>
              {ringArea !== null && <span className="text-[13px] text-fg-soft">{ha(ringArea)}</span>}
            </div>
          )}
          {step && pick !== null && mode !== 'move' && (
            <div className="flex flex-wrap gap-2">
              <button type="button" className={plain} disabled={busy || !canCorrect || !!ring} onClick={() => setMode('add')}>
                This part too
              </button>
              <button type="button" className={plain} disabled={busy || !canCorrect || !!ring} onClick={() => setMode('remove')}>
                Not this part
              </button>
              <button
                type="button"
                className={plain}
                disabled={busy || !picked}
                onClick={() => {
                  if (!ring && picked) line.start(picked.geometry.coordinates[0].slice(0, -1) as Corner[], picked.area_ha);
                  setMode('move');
                }}
              >
                Move the line
              </button>
              <button type="button" className={plain} disabled={busy} onClick={back}>
                Back
              </button>
              <button
                type="button"
                className={strong}
                disabled={busy || keep.isPending || !picked || (!!ring && ringArea === null)}
                onClick={() =>
                  keep.mutate(
                    { taps: step.taps, pick, ...(ring ? { moved: ring } : {}) },
                    { onSuccess: () => startAgain('off'), onError: (e) => setProblem(e.message) },
                  )
                }
              >
                Keep
              </button>
            </div>
          )}
          {step && pick !== null && corrections > 0 && canCorrect && !ring && mode === 'review' && !folded && (
            <p className="m-0 text-[12px] text-fg-muted">Worse than before? Back takes the last tap away.</p>
          )}
          {step && pick !== null && !canCorrect && !ring && mode !== 'move' && !folded && (
            <p className="m-0 text-[12px] text-fg-muted">No corrections left for this field. Keep it, go back, or start again.</p>
          )}
          {problem && (
            <p role="alert" className="m-0 text-[13px] text-caramel-hi">
              {problem}
            </p>
          )}
          <div className={folded ? 'hidden' : 'flex items-center justify-between gap-3'}>
            <button type="button" className={link} onClick={() => giveUp('started_again', 'first')}>
              Start again
            </button>
            <button type="button" className={link} onClick={() => giveUp('closed', 'off')}>
              Close
            </button>
          </div>
        </>
      )}
      {inDrawer && mode === 'off' && !counting && kept.length === 0 && (
        <p className="m-0 text-[13px] leading-snug text-fg-muted">
          Tap inside a field on the photo and Ingabe draws its outline. You check it, and it is yours to name.
        </p>
      )}
      {kept.length > 0 && mode === 'off' && (listed || inDrawer) && !counting && (
        <ul className={`m-0 flex list-none flex-col p-0 ${inDrawer ? '-mx-1' : 'max-h-40 gap-1 overflow-y-auto'}`}>
          {kept.map((k) => (
            <li key={k.id} className="text-[13px]">
              <button
                type="button"
                aria-pressed={k.id === selectedId}
                className={`flex min-h-11 w-full cursor-pointer items-center justify-between gap-3 rounded-[10px] px-2 text-left hover:bg-white/[0.06] ${k.id === selectedId ? 'bg-white/10' : ''}`}
                onClick={() => {
                  setSelectedId(k.id);
                  setRemoving(false);
                  setNaming(null);
                  setGrowing(false);
                  setListed(false);
                  // the whole field lands above (or beside) this panel, not under it: closer when it was a
                  // speck on the screen, further out when the map was left so close that its line ran off
                  const room = drawerPadding();
                  const box = boundsOf(k.geometry.coordinates[0] ?? []);
                  // no camera: the room left is smaller than what the drawer takes (a phone on its side); a fit
                  // would then leave the map where it was, so the field is centred as before
                  const camera = room && box ? map?.cameraForBounds(box, { padding: room, maxZoom: FIELD_MAX_ZOOM }) : undefined;
                  if (camera) map?.easeTo({ ...camera, duration: 600 });
                  else map?.easeTo({ center: k.centre, offset: room ? [0, (room.top - room.bottom) / 2] : [0, -140] });
                }}
              >
                <span className="flex min-w-0 flex-col">
                  <span className="truncate text-[14px] font-semibold">{k.facts?.name ?? fieldName(k)}</span>
                  {k.facts?.plants_said && <span className="text-fg-muted">{k.facts.plants_said}</span>}
                </span>
                <span className="shrink-0 text-fg-soft tabular-nums">{k.facts?.area_said ?? ha(k.area_ha)}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      {open && !folded && (
        <details className="text-[12.5px] leading-snug text-fg-soft">
          <summary className="flex min-h-11 sm:min-h-9 cursor-pointer items-center">What was measured, and what was not</summary>
          <p className="m-0 mt-1">{state.data?.measured}</p>
          <p className="m-0 mt-1">{state.data?.cover_measured}</p>
        </details>
      )}
    </div>
  );
}
