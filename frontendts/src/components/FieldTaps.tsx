import { useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronUp } from 'lucide-react';
import type { MapMouseEvent, Map as MLMap } from 'maplibre-gl';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import { Fold } from '@/components/Fold';
import { Trouble } from '@/components/Trouble';
import {
  type Corner,
  type FieldPreparing,
  type KeptOutline,
  type LandFacts,
  landChanged,
  measureMovedLine,
  outlinesFor,
  type Tap,
  type TapOutline,
  type TurnDownReason,
  turnDown,
  useCountChecked,
  useFieldTapState,
  useKeepOutline,
  useMoveFieldLine,
  useNameCrops,
  useNameField,
  useRemoveOutline,
} from '@/hooks/useFieldTaps';
import { useFieldYear } from '@/hooks/useFieldYear';
import type { LandDay } from '@/hooks/useLandDay';
import { movingLine, useLineMove } from '@/hooks/useLineMove';
import { LAND_COLOUR, OWN_FIELDS, outlineFill, PICKED_COLOUR, useOutlines } from '@/hooks/useOutlines';
import { useFieldParcels } from '@/hooks/useParcels';
import { useSpotlight } from '@/hooks/useSpotlight';
import type { HandLine } from '@/lib/handLine';
import { hectares as ha } from '@/lib/hectares';
import { TEXT_BUTTON as link, PLAIN as plain, STRONG as strong } from '@/lib/landButtons';
import { figureOn, figuresOf, landOnPhoto } from '@/lib/landMaps';
import { useLandPlaces } from '@/lib/landPlaces';
import { useMayEdit } from '@/lib/mayEdit';
import type { ServerError } from '@/lib/serverError';
import { showOutline } from '@/lib/showOutline';
import { smallThingAt } from '@/lib/tappedFeature';
import type { MapLayer } from '@/lib/types';
import { CountCheck } from './CountCheck';
import { FieldFlights } from './FieldFlights';
import { FieldRecords } from './FieldRecords';
import { InPlace } from './InPlace';
import { LandCard, landAbout, landFacts } from './LandCard';
import { useInDrawer } from './MapDrawer';
import { MoveLine } from './MoveLine';
import { MyCrop } from './MyCrop';
import { LandRow } from './PlotList';

// Tap a field on a prepared drone photo: up to three outlines come back, the reader picks one, may correct it
// ("this part too" / "not this part"), goes back a step if a correction made it worse, and keeps it. Every outline,
// area and limit comes from the server; this component draws them and sends taps.

export const SOURCE = OWN_FIELDS;
const CHOICE_COLOURS = [PICKED_COLOUR, '#38bdf8', '#f472b6'];
const CHOICE_NAMES = ['A', 'B', 'C'];
const FOLDED_KEY = 'ingabe.fieldTapsFolded';

/** What is being done with a field on the photo: "tap" waits for a tap inside one, and the plots already found stay there,
 * so what is missing shows; "line" has an outline of it on the land, alone. */
export type FieldWork = 'tap' | 'line' | null;

/** The land whose card is open: what the question box calls it, how Sage is told of it, where it is, and its own figures on the maps of
 * the farm it is part of (landMaps.OwnLand). */
export interface PickedLand {
  name: string;
  about: string;
  at: [number, number];
  photo: string;
  facts?: LandFacts;
  /** Closes its card, unless another one is open by then or its line is being moved. */
  close: () => void;
}

/** One step of the work on a field: the taps so far and what the server drew for them. */
interface Step {
  taps: Tap[];
  outlines: TapOutline[];
  leftOut: number; // first-tap choices not offered: they ran along the edge of what was read here
}

// off: closed. first: waiting for the first tap, or showing its three outlines. review: one outline picked.
// add / remove: waiting for a correcting tap. move: the reader pulls the line of the picked outline.
type Mode = 'off' | 'first' | 'review' | 'add' | 'remove' | 'move';

// Green cover in whole per cent: the test put a typical field within about 3 points, so a decimal would claim more.
// Empty when it was not measured (yet): the reason, if any, is shown on its own line.
const coverText = (field: KeptOutline) =>
  typeof field.green_cover?.share === 'number' ? `green cover ${Math.round(field.green_cover.share * 100)}%` : '';
/** A kept field's name while the server's wording of it is not at hand: the same words (field_facts.name). */
const fieldName = (k: KeptOutline) => (k.name ? `${k.name} · field ${k.number}` : `Field ${k.number}`);
/** Its size in the server's words, and in the same ones until those are at hand. */
const sizeOf = (k: KeptOutline) => k.facts?.area_said ?? ha(k.area_ha);
/** The line on the map is then not quite the one the reader drew: say why. */
const sayWhereItEnds = ({ number, cut_by }: KeptOutline) => {
  if (cut_by) toast(`Field ${number} ends where Field ${cut_by} begins.`);
};

const closed = (ring: Corner[]): GeoJSON.Polygon => ({ type: 'Polygon', coordinates: [[...ring, ring[0]]] });

// Where the outlines offered are not the field, or there are none, the reader draws it: a square around their tap, its
// corners pulled to the field's own. It is this wide on the screen, so its dots are well apart, and never a farm wide.
const SQUARE_PX = 160;
const SQUARE_MOST_M = 100;

function squareAround(map: MLMap, { lon, lat }: Tap): Corner[] {
  const at = map.project([lon, lat]);
  const edge = map.unproject([at.x + SQUARE_PX / 2, at.y]);
  const east = 111_320 * Math.cos((lat * Math.PI) / 180);
  const north = 110_540;
  const half = Math.min(Math.hypot((edge.lng - lon) * east, (edge.lat - lat) * north), SQUARE_MOST_M / 2);
  const [x, y] = [half / east, half / north];
  return [
    [lon - x, lat - y],
    [lon + x, lat - y],
    [lon + x, lat + y],
    [lon - x, lat + y],
  ];
}

const point = (at: [number, number], properties: Record<string, string>): GeoJSON.Feature => ({
  type: 'Feature',
  geometry: { type: 'Point', coordinates: at },
  properties,
});

/** The reader's kept fields, each with its name and, under it, its own figure on the map of the land that shows (`kind`); the open one is its line alone: its name is on its card, and nothing lies on
 * its photo. */
function keptOnLand(
  kept: KeptOutline[],
  selected: string | null,
  kind: string | null,
  days: Record<string, string> | null,
): GeoJSON.Feature[] {
  return kept.flatMap((k) => [
    {
      type: 'Feature' as const,
      geometry: k.geometry,
      properties: { id: k.id, colour: LAND_COLOUR, ...(k.id === selected ? { width: 3, fill: 0 } : { width: 2 }) },
    },
    // "Field 1", never a bare number: Ingabe's own plots carry those, and Plot 1 is another piece of land
    ...(k.id === selected
      ? []
      : [point(k.centre, { kind: 'label', label: k.name ?? `Field ${k.number}`, said: figureOn(k.facts, kind, days) })]),
  ]);
}

/** The field being outlined: the outlines offered or the one picked, its own line once the reader moved or drew it (with a
 * dot on each corner while they do), and the taps that made it. */
function outlining({ taps, outlines }: Step, pick: number | null, ring: Corner[] | null, moving: HandLine | null): GeoJSON.Feature[] {
  const colour =
    CHOICE_COLOURS[
      Math.max(
        0,
        outlines.findIndex((o) => o.choice === pick),
      )
    ];
  const lines: GeoJSON.Feature[] = !ring
    ? outlines.flatMap((o, i) =>
        pick === null || o.choice === pick
          ? [{ type: 'Feature' as const, geometry: o.geometry, properties: { colour: CHOICE_COLOURS[i], width: 3 } }]
          : [],
      )
    : moving
      ? movingLine(moving, colour)
      : [{ type: 'Feature', geometry: closed(ring), properties: { colour, width: 3 } }];
  return [
    ...lines,
    ...taps.flatMap((t) => [
      point([t.lon, t.lat], { kind: 'tap', colour: t.add ? '#22c55e' : '#ef4444' }),
      // not by colour alone: "this part too" carries a plus, "not this part" a minus
      point([t.lon, t.lat], { kind: 'label', label: t.add ? '+' : '−' }),
    ]),
  ];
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
  plotPicked = false,
  paused = false,
  landDay = null,
}: {
  map: MLMap | null;
  layers: MapLayer[];
  hiddenLayerIDs: string[];
  /** Told what is being done with a field on the photo, so the rest of the map stays out of the way of the taps. */
  onTapping?: (work: FieldWork) => void;
  /** Told whether a field is picked or being outlined: the map's drawer then shows this panel. */
  onBusy?: (busy: boolean) => void;
  /** Told the picked field, for the map's question box: its name, and the words that tell Sage which field is asked about. */
  onPicked?: (land: PickedLand | null) => void;
  /** Sends a question to Sage on this map. */
  onAskSage?: (prompt: string) => void;
  /** An answer is drawn on the photo: the kept fields step aside, so its plots are the only ones there. */
  answerOnPhoto?: boolean;
  /** The card of a plot Ingabe found has the drawer: this panel's own list waits behind it. */
  plotPicked?: boolean;
  /** That plot's line is being moved: a press on the map is for its line alone. */
  paused?: boolean;
  /** The day a person chose for the map of the land, with its photo's fields on that day; null: their newest. */
  landDay?: Pick<LandDay, 'photo' | 'fields'> | null;
}) {
  const inDrawer = useInDrawer();
  const mayEdit = useMayEdit();
  const photo = useMemo(() => layers.find((l) => l.type === 'raster' && !hiddenLayerIDs.includes(l.id)) ?? null, [layers, hiddenLayerIDs]);
  const layerId = photo?.id ?? null;
  const state = useFieldTapState(layerId);
  const keep = useKeepOutline(layerId);
  const remove = useRemoveOutline(layerId);
  const rename = useNameField(layerId);
  const nameCrops = useNameCrops(layerId);
  const moveLine = useMoveFieldLine(layerId);
  const [mode, setMode] = useState<Mode>('off');
  const [steps, setSteps] = useState<Step[]>([]);
  const [pick, setPick] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [listed, setListed] = useState(false);
  // The kept field the reader clicked: its number and size show, and a question about it can go to Sage.
  const [selectedId, setSelectedId] = useState<string | null>(null);
  // What the reader does with the picked field on the photo: taps their crop, checks the plant count, or moves its line.
  const [doing, setDoing] = useState<'crop' | 'check' | 'line' | null>(null);
  const [missed, setMissed] = useState<Tap | null>(null); // a tap no outline was found under: they can draw the field there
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
    () => (layerId && firstTap ? (corners: Corner[]) => measureMovedLine(layerId, { first_tap: firstTap }, corners) : null),
    [layerId, firstTap],
  );
  const line = useLineMove({ map, on: mode === 'move', keep: firstTap, measure, say: setProblem });
  const { ring, area: ringArea, drop: dropLine } = line;
  const landKind = landOnPhoto(layers, hiddenLayerIDs, photo?.id);
  const landFigures = figuresOf(landDay, photo?.id);
  const onLand: GeoJSON.FeatureCollection = {
    type: 'FeatureCollection',
    features: [
      ...keptOnLand(doing === 'line' ? kept.filter((k) => k.id !== selected?.id) : kept, selected?.id ?? null, landKind, landFigures),
      ...(step ? outlining(step, pick, ring, mode === 'move' ? line.shape : null) : []),
    ],
  };
  useOutlines(map, SOURCE, prepared && !(answerOnPhoto && mode === 'off' && !selected) ? onLand : null);
  // a line that is being moved needs the land on both sides of it
  const through = useFieldYear(photo?.id, selected?.geometry);
  const parcels = useFieldParcels(map, 'field-parcels', photo?.id, selected?.geometry, doing !== 'line');
  useSpotlight(map, selected && doing !== 'line' ? selected.geometry : null, outlineFill(SOURCE));

  const startAgain = useCallback(
    (next: Mode) => {
      round.current += 1;
      dropLine();
      setSteps([]);
      setPick(null);
      setMissed(null);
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
      setMissed(null);
      const waiting = setTimeout(() => setSlow(true), 1200);
      const asked = round.current;
      try {
        const { outlines, left_out } = await outlinesFor(layerId, taps, chosen);
        const leftOut = left_out ?? 0;
        if (asked !== round.current) return; // the reader closed or started again while this was on its way
        if (outlines.length === 0) {
          if (taps.length === 1) {
            record(taps, null, 'no_outline');
            setMissed(taps[0]);
            setProblem('No outline found under that tap. Tap the field again, or draw it yourself.');
            return;
          }
          setProblem('That correction left no outline. Go back a step.');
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
    if (!map || mode !== 'off' || !prepared || doing || paused) return; // while the crop is tapped, a click is a tap
    const onClick = (e: MapMouseEvent) => {
      if (smallThingAt(map, e.point)) return; // a photo's dot on the field was aimed at, not the field
      const hit = map.queryRenderedFeatures(e.point, { layers: [outlineFill(SOURCE)] }).find((f) => f.properties?.id);
      setSelectedId(hit ? String(hit.properties.id) : null);
    };
    map.on('click', onClick);
    return () => {
      map.off('click', onClick);
    };
  }, [map, mode, prepared, doing, paused]);

  const open = mode !== 'off' && !!layerId && prepared;
  const onItsLand = !!doing && !!selected;
  // biome-ignore lint/correctness/useExhaustiveDependencies: another field, or none, ends what was being done with this one
  useEffect(() => setDoing(null), [selectedId, mode]);
  const work: FieldWork = onItsLand || (open && step) ? 'line' : open ? 'tap' : null;
  useEffect(() => {
    onTapping?.(work);
    return () => onTapping?.(null);
  }, [work, onTapping]);

  const inUse = mode !== 'off' || !!selectedId;
  useEffect(() => {
    onBusy?.(inUse);
    return () => onBusy?.(false);
  }, [inUse, onBusy]);

  const pickedName = selected ? fieldName(selected) : null;
  const pickedAbout =
    selected &&
    `About Field ${selected.number}, a field I outlined myself on the drone photo "${photo?.name ?? ''}" (not a plot Ingabe found; Field ${selected.number} of my outlined fields: ${ha(selected.area_ha)}${coverText(selected) ? `, ${coverText(selected)}` : ''}, centred at latitude ${selected.centre[1]}, longitude ${selected.centre[0]}):`;
  const [pickedLon, pickedLat] = selected?.centre ?? [0, 0];
  const [pickedOn, pickedFacts, pickedId] = [photo?.id, selected?.facts, selected?.id];
  const atWork = useRef(false);
  atWork.current = doing !== null;
  useEffect(() => {
    const open = pickedName && pickedAbout && pickedOn;
    const close = () => setSelectedId((now) => (now === pickedId && !atWork.current ? null : now));
    onPicked?.(
      open ? { name: pickedName, about: pickedAbout, at: [pickedLon, pickedLat], photo: pickedOn, facts: pickedFacts, close } : null,
    );
    return () => onPicked?.(null);
  }, [pickedName, pickedAbout, pickedLon, pickedLat, pickedOn, pickedFacts, pickedId, onPicked]);

  const listing = kept.length > 0 && mode === 'off' && (inDrawer ? !selected : listed && !doing);
  const places = useLandPlaces(
    layerId,
    inDrawer && listing,
    kept.map((k) => `Field ${k.number}`),
  );

  if (plotPicked && inDrawer && !inUse) return null;
  if (layerId && state.data?.preparing) return <Preparing {...state.data.preparing} />;
  // without it the drawer says that fields cannot be outlined here, while nobody knows yet
  if (inDrawer && layerId && state.isPending) return <p className="m-0 px-1 text-[13px] text-fg-muted">Looking for your fields…</p>;
  if (!layerId || !prepared) return null;

  /** Leave the field being outlined without keeping it. */
  const giveUp = (reason: TurnDownReason, next: Mode) => {
    if (step?.outlines.length) record(step.taps, pick, reason); // one being drawn was told when its outlines were turned down
    startAgain(next);
  };

  /** The reader draws the field themselves, from a square around the spot they tapped. */
  const drawIt = (tap: Tap) => {
    if (!map) return;
    startAgain('move');
    setSteps([{ taps: [tap], outlines: [], leftOut: 0 }]);
    line.start(squareAround(map, tap), null);
  };

  /** Keeps the outline picked (null: none of them, the reader drew it), with its line as they moved it. */
  const keepIt = (chosen: number | null) => {
    if (!step) return;
    keep.mutate(
      { taps: step.taps, pick: chosen, ...(ring && { moved: ring }) },
      {
        onSuccess: (field) => {
          sayWhereItEnds(field);
          startAgain('off');
        },
        onError: (error) => setProblem(error.message),
      },
    );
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

  const picked = pick !== null ? (step?.outlines.find((o) => o.choice === pick) ?? null) : null;
  const size = (area: number) => ha(area, kept[0] && sizeOf(kept[0])); // in the unit of the fields already in the list
  const canCorrect = corrections < (state.data?.max_corrections ?? 0);
  // Idle (nothing being outlined, no field picked) the panel is one small row at the bottom left, clear of the
  // bottom centre where Sage's answer shows, and above it where a narrow screen makes the answer reach the corner
  // (like "Hide panels"): an answer on screen must never cover "Outline a field".
  const docked = mode === 'off' && !selected;
  const drawing = mode === 'move' && pick === null;

  const rows = kept.map((k) => (
    <InPlace key={k.id} at={inDrawer ? places.of(`Field ${k.number}`) : undefined}>
      <li className="-order-1">
        <LandRow
          name={k.facts?.name ?? fieldName(k)}
          called={`Field ${k.number}`}
          more={
            [k.facts?.more, state.data?.plants_counting && !k.facts?.plants_said ? 'plants being counted…' : null]
              .filter(Boolean)
              .join(' · ') || null
          }
          size={sizeOf(k)}
          lit={k.id === selectedId}
          aria-pressed={k.id === selectedId}
          onClick={() => {
            setSelectedId(k.id);
            setListed(false);
            showOutline(map, k.geometry, k.centre); // the whole field lands beside (or above) this panel, not under it
          }}
        />
      </li>
    </InPlace>
  ));
  if (listing && inDrawer && places.oneOpen) return <>{rows}</>;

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
      {selected && doing === 'crop' && <MyCrop map={map} layerId={layerId} field={selected} onClose={() => setDoing(null)} />}
      {selected && doing === 'check' && (
        <CountCheck
          map={map}
          layerId={layerId}
          field={selected}
          onSaved={() => {
            // a check is a fact of the field: the field's row, the question cards and their answers all carry it
            void client.invalidateQueries({ queryKey: ['field-count-check', layerId] });
            void landChanged(client, layerId);
          }}
          onClose={() => setDoing(null)}
        />
      )}
      {selected && doing === 'line' && (
        <MoveLine
          map={map}
          layerId={layerId}
          name={fieldName(selected)}
          outline={selected.geometry}
          areaHa={selected.area_ha}
          areaSaid={sizeOf(selected)}
          centre={selected.centre}
          onKeep={(moved) => moveLine.mutateAsync({ id: selected.id, moved }).then(sayWhereItEnds)}
          onClose={() => setDoing(null)}
        />
      )}
      {selected && !doing && (
        <LandCard
          key={selected.id}
          photo={photo?.id}
          name={selected.facts?.name ?? fieldName(selected)}
          called={`Field ${selected.number}`}
          about={landAbout(selected.facts, sizeOf(selected))}
          aboutNote={selected.by_hand ? 'Line drawn by hand' : null}
          known={landFacts(selected.facts, {
            countedByItself: state.data?.counts_by_itself,
            counting: state.data?.plants_counting,
            cover: selected.green_cover,
            through,
            parcels,
          })}
          through={through}
          crops={{
            options: state.data?.crop_options ?? [],
            most: state.data?.max_crops ?? 1,
            named: selected.facts?.crops ?? [],
          }}
          ownName={selected.name ?? null}
          nameNote={`It stays Field ${selected.number} too. A document that uses this name is offered for this field, not linked by itself.`}
          off={{ button: 'Remove', sure: { ask: `Remove Field ${selected.number}? Its number will not be used again.`, yes: 'Remove' } }}
          onBack={inDrawer ? () => setSelectedId(null) : undefined}
          {...(mayEdit && {
            onCrops: (crops) => nameCrops.mutateAsync({ id: selected.id, crops }),
            onMoveLine: () => setDoing('line'),
            onName: (name) => rename.mutateAsync({ id: selected.id, name }),
            onTakeOff: () => remove.mutateAsync(selected.id).then(() => setSelectedId(null)),
            onAsk: onAskSage && ((asked) => onAskSage(`${pickedAbout} ${asked}`)),
          })}
        >
          <FieldFlights
            flights={selected.facts?.flights ?? []}
            note={state.data?.flights_note}
            notToldApart={state.data?.photos_not_told_apart}
          />
          {checked.data?.checked && <p className="m-0 text-[12.5px] text-fg-soft">{checked.data.checked.said}</p>}
          <FieldRecords layerId={layerId} field={selected} />
          {mayEdit && !state.data?.counts_by_itself && (
            <div className="flex flex-wrap gap-2">
              <button type="button" className={plain} onClick={() => setDoing('crop')}>
                Count my crop
              </button>
              <button type="button" className={plain} onClick={() => setDoing('check')}>
                Check the count
              </button>
            </div>
          )}
        </LandCard>
      )}
      {onItsLand || (inDrawer && selected) || (!mayEdit && !kept.length) ? null : mode === 'off' ? (
        <div className="flex items-center justify-between gap-3">
          {inDrawer ? null : kept.length ? (
            <button
              type="button"
              className="inline-flex min-h-11 pointer-fine:min-h-9 cursor-pointer items-center text-[13px] text-fg-soft underline"
              onClick={() => setListed(!listed)}
            >
              {kept.length} field{kept.length === 1 ? '' : 's'} outlined · {listed ? 'hide' : 'show'}
            </button>
          ) : (
            <span className="text-[13px] text-fg-soft">Outline a field by tapping it</span>
          )}
          {mayEdit && (
            <button type="button" className={strong} onClick={() => startAgain('first')}>
              Outline a field
            </button>
          )}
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
                  : drawing
                    ? 'Drag each dot to a corner of your field. Drag the line itself to add a corner.'
                    : pick === null
                      ? 'Which outline is your field?'
                      : mode === 'add'
                        ? 'Tap a part of the field the outline missed.'
                        : mode === 'remove'
                          ? 'Tap a part the outline should not cover.'
                          : mode === 'move'
                            ? 'Drag a dot to the true corner. Drag the line itself to add a corner.'
                            : ring
                              ? `Your field: ${ringArea === null ? 'not an outline' : size(ringArea)} · line moved by hand`
                              : `Your field: ${picked ? size(picked.area_ha) : 'no outline'}`}
            </p>
            {!inDrawer && (
              <button
                type="button"
                className="-mr-1 -mt-1 inline-flex min-h-11 min-w-11 shrink-0 cursor-pointer items-center justify-center rounded-[10px] text-fg-soft hover:bg-raised pointer-fine:min-h-9 pointer-fine:min-w-9"
                aria-label={folded ? 'Show the whole panel' : 'Fold the panel'}
                aria-expanded={!folded}
                title={folded ? 'Show the whole panel' : 'Fold the panel, to see more of the photo'}
                onClick={() => setFolded(!folded)}
              >
                {folded ? <ChevronUp className="size-4" /> : <ChevronDown className="size-4" />}
              </button>
            )}
          </div>
          {step && pick === null && !drawing && (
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
                  {CHOICE_NAMES[i]} · {size(o.area_ha)}
                </button>
              ))}
              <button
                type="button"
                className={plain}
                onClick={() => {
                  record(step.taps, null, 'none_of_these');
                  drawIt(step.taps[0]);
                }}
              >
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
          {step && mode === 'move' && (
            <div className="flex flex-wrap items-center gap-2">
              {drawing ? (
                <button
                  type="button"
                  className={strong}
                  disabled={keep.isPending || !line.canUndo || !ring || ringArea === null}
                  onClick={() => keepIt(null)}
                >
                  Keep this line
                </button>
              ) : (
                <button type="button" className={strong} onClick={() => setMode('review')}>
                  Done
                </button>
              )}
              <button type="button" className={plain} disabled={!line.canUndo} onClick={line.undoLast}>
                Undo last
              </button>
              {drawing ? (
                <button type="button" className={plain} onClick={() => giveUp('closed', 'off')}>
                  Cancel
                </button>
              ) : (
                <button type="button" className={plain} onClick={back}>
                  Undo all
                </button>
              )}
              {ringArea !== null && <span className="text-[13px] text-fg-soft">{size(ringArea)}</span>}
            </div>
          )}
          {step && pick !== null && mode !== 'move' && (
            <>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className={strong}
                  disabled={busy || keep.isPending || !picked || (!!ring && ringArea === null)}
                  onClick={() => keepIt(pick)}
                >
                  Keep
                </button>
                <button type="button" className={plain} disabled={busy} onClick={back}>
                  Back
                </button>
                <button type="button" className={plain} onClick={() => giveUp('closed', 'off')}>
                  Cancel
                </button>
              </div>
              <div className="flex flex-wrap gap-2">
                {(['add', 'remove'] as const).map((tool) => (
                  <button
                    key={tool}
                    type="button"
                    aria-pressed={mode === tool}
                    className={`${plain} aria-pressed:border-caramel aria-pressed:text-caramel`}
                    disabled={busy || !canCorrect || !!ring}
                    onClick={() => {
                      setProblem(null);
                      setMode(mode === tool ? 'review' : tool);
                    }}
                  >
                    {tool === 'add' ? 'This part too' : 'Not this part'}
                  </button>
                ))}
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
              </div>
            </>
          )}
          {step && pick !== null && corrections > 0 && canCorrect && !ring && mode === 'review' && !folded && (
            <p className="m-0 text-[12px] text-fg-muted">Worse than before? Back takes the last tap away.</p>
          )}
          {step && pick !== null && !canCorrect && !ring && mode !== 'move' && !folded && (
            <p className="m-0 text-[12px] text-fg-muted">No corrections left for this field. Keep it, go back, or move its line.</p>
          )}
          {problem && <Trouble>{problem}</Trouble>}
          {missed && !busy && (
            <button type="button" className={`${plain} self-start`} onClick={() => drawIt(missed)}>
              Draw it myself
            </button>
          )}
          {pick === null && !drawing && !folded && (
            <div className="flex items-center gap-3">
              <button type="button" className={plain} onClick={() => giveUp('closed', 'off')}>
                Cancel
              </button>
              {step && (
                <button type="button" className={link} onClick={() => giveUp('started_again', 'first')}>
                  Tap another place
                </button>
              )}
            </div>
          )}
        </>
      )}
      {listing && (
        <ul className={`m-0 flex list-none flex-col p-0 ${inDrawer ? '-mx-2 -mb-3 empty:hidden' : 'max-h-40 gap-1 overflow-y-auto'}`}>
          {rows}
        </ul>
      )}
      {step && !drawing && !folded && (
        <Fold label="How sure is this">
          <p>{state.data?.measured}</p>
          <p>{state.data?.cover_measured}</p>
        </Fold>
      )}
    </div>
  );
}
