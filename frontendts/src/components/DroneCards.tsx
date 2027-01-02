import { useQueryClient } from '@tanstack/react-query';
import { ChevronDown, ChevronLeft, ChevronRight, FileUp, LoaderCircle } from 'lucide-react';
import type { ExpressionSpecification, GeoJSONSource, LayerSpecification, Map as MLMap } from 'maplibre-gl';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { AskSageBox } from '@/components/AskSageBox';
import {
  AnswerBody,
  AnswerDownloads,
  AnswerTerms,
  AskSageChips,
  CardsPanel,
  NoAnswer,
  type PanelTeaser,
  panelOffset,
  panelPadding,
  StatusIcon,
  useCollapsed,
} from '@/components/CardAnswer';
import { CropPicker } from '@/components/CropPicker';
import { AskForCloseLook, SeenUpClose } from '@/components/FarmCloseLook';
import type { FieldWork, PickedLand } from '@/components/FieldTaps';
import { FoundLand, notOwn, onLand } from '@/components/FoundLand';
import { ToolSlot, useActiveTool, useCardPlace, useInDrawer, useOpenTool } from '@/components/MapDrawer';
import { PhotoBandsForm } from '@/components/PhotoBands';
import { BY_PLANTS, PlotList } from '@/components/PlotList';
import { Trouble } from '@/components/Trouble';
import { ANSWER_FILL, ANSWER_SOURCE, ANSWER_SPOTS, useAnswerPlots } from '@/hooks/useAnswerPlots';
import { rememberAsked, useOthersAsked } from '@/hooks/useAskedQuestions';
import { useCardFocus } from '@/hooks/useCardFocus';
import {
  type DroneCard,
  type DroneCardAnswer,
  type DroneDeck,
  useAddFarmRecord,
  useCheckPlot,
  useDroneCardAnswer,
  useDroneDeck,
  useRemoveFarmRecord,
} from '@/hooks/useDroneCards';
import type { LandDay } from '@/hooks/useLandDay';
import { OWN_FIELDS, outlineFill } from '@/hooks/useOutlines';
import { PARCEL_NUMBERS_FROM } from '@/hooks/useParcels';
import { usePhotoBands } from '@/hooks/usePhotoBands';
import { useSeenPlaces } from '@/hooks/useSeenPlaces';
import type { AskSage } from '@/lib/cardAnswer';
import { deckQuestions, suggested } from '@/lib/deckQuestions';
import { figuresOf, landOnPhoto } from '@/lib/landMaps';
import { useMayEdit } from '@/lib/mayEdit';
import { OPENING_MAX_ZOOM } from '@/lib/openingView';
import type { AnswerCard, MapLayer } from '@/lib/types';

// The question cards for a drone photo, over the map. Everything shown comes
// from the server (src/services/drone_cards.py); this file only lays it out
// and draws the answer's outlines on the photo.

const COLLAPSED_KEY = 'ingabe.droneCards.collapsed';

const SOURCE = ANSWER_SOURCE;
const LAYERS = { fill: ANSWER_FILL, casing: 'drone-card-casing', line: 'drone-card-line' };
// The rest of the photo is dimmed under the plots an answer points at, so they stand out at a glance.
const SPOTLIGHT = { source: 'drone-card-spotlight', fill: 'drone-card-spotlight-fill' };
// Exact spots measured inside those plots (bare soil), drawn bright above everything else.
const SPOTS = { source: 'drone-card-spots', fill: ANSWER_SPOTS, line: 'drone-card-spots-line' };
// A short word on each plot that matters ("Gaps", "Weeds", "Maize"), dark on caramel so it reads like a tag.
// Only once plots are big enough to carry one: further out, dozens of tags hide the photo.
const BADGE_LAYER = 'drone-card-badge';
const BADGE_MIN_ZOOM = 16;
// Far out, a plot is a few pixels wide: it shows as a solid patch of colour with a hairline edge. Close in,
// the colour fades so the crop inside shows, and the edge carries the plot.
const FAR_ZOOM = 14;
const NEAR_ZOOM = 18;
// From FADE_ZOOM a plot fills the screen, and by CLOSE_ZOOM its single plants show: a colour that says how many there
// are must not hide them.
const FADE_ZOOM = 19.5;
const CLOSE_ZOOM = 21;
const EMPTY: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
// The satellite basemap's glyph server has this font; plot numbers show from this zoom on.
const LABEL_FONT = ['Open Sans Semibold'];
const LABEL_MIN_ZOOM = 15.5;
// A plot's name or number; under it, in larger letters, what the answer says of it when it says something ("6,900").
const PLOT_NAME = ['coalesce', ['get', 'tag'], ['to-string', ['get', 'number']]] as ExpressionSpecification;
const PLOT_WORDS = [
  'case',
  ['has', 'said'],
  ['format', PLOT_NAME, { 'font-scale': 0.8 }, '\n', {}, ['get', 'said'], {}],
  PLOT_NAME,
] as unknown as ExpressionSpecification;
// From where the land register's numbers stand on the map, a parcel that has one there says only what it adds to it. Two layers,
// for a label's words change only at whole zoom levels, and those numbers come between two.
const LABELS = [
  { id: 'drone-card-label', minzoom: LABEL_MIN_ZOOM, maxzoom: PARCEL_NUMBERS_FROM, words: PLOT_WORDS },
  {
    id: 'drone-card-label-near',
    minzoom: PARCEL_NUMBERS_FROM,
    maxzoom: 24,
    words: ['case', ['has', 'numbered'], ['coalesce', ['get', 'said'], ''], PLOT_WORDS] as unknown as ExpressionSpecification,
  },
];

// A count is read first and grows as the plots do; a reason why there is none stays quiet.
const WORDS_SIZE = [
  'interpolate',
  ['linear'],
  ['zoom'],
  17.5,
  ['case', ['has', 'share'], 11, 10],
  19,
  ['case', ['has', 'share'], 15, 12],
] as unknown as ExpressionSpecification;

type Paint<T> = T | ExpressionSpecification;
type OverlayStyle = {
  fill: Paint<string>;
  /** Fill close in; `farFill` is the fill zoomed out (the same when not given). */
  fillOpacity: Paint<number>;
  farFill?: Paint<number>;
  /** Fill right over the plants (CLOSE_ZOOM), for a colour that would hide them there. */
  closeFill?: Paint<number>;
  line: Paint<string>;
  width: Paint<number>;
  /** Plot numbers on the photo. */
  numbers: boolean;
  /** The legend's swatch. */
  swatch: { fill: string; line: string };
};

// Plots in the least green fifth are filled, plots showing mostly soil shaded lightly; the server sets each group.
const BY_GROUP = <T,>(leastGreen: T, mostlySoil: T, other: T): ExpressionSpecification =>
  ['match', ['get', 'group'], 'least_green', leastGreen, 'mostly_soil', mostlySoil, other] as ExpressionSpecification;

// Crop colours on the crop map: warm, told apart, and no green (the photo is green). Unknown crops are grey.
const CROP_COLOURS: Record<string, string> = {
  maize: '#F2C14E',
  beans: '#C2410C',
  cassava: '#F0C896',
  banana: '#B5651D',
  sorghum: '#8E3B2F',
  pineapple: '#E8743B',
  rice: '#FFF1E6',
  irish_potato: '#A0785A',
  sweet_potato: '#D97757',
  soybean: '#E9B987',
  groundnut: '#C9A27E',
  coffee: '#6B3E26',
  tea: '#9C6B4E',
  sugarcane: '#D4A373',
  vegetables: '#E07A5F',
  fruit_trees: '#B56576',
  grass_or_pasture: '#BFB5A8',
  woodlot: '#7A6A5E',
  fallow_or_bare: '#5C4A3E',
  other: '#9E9188',
};
const UNSURE_COLOUR = '#8C7B6E';
const BY_CROP = ['match', ['get', 'crop'], ...Object.entries(CROP_COLOURS).flat(), UNSURE_COLOUR] as unknown as ExpressionSpecification;
const FLAGGED: ExpressionSpecification = ['==', ['get', 'flag'], true];

// How each kind of answer is drawn on the photo (styling only; the kind comes from the server).
const OVERLAY_STYLE: Record<NonNullable<DroneCardAnswer['overlay']>['kind'], OverlayStyle> = {
  bare: { fill: '#F0C896', fillOpacity: 0.32, line: '#FFF7EC', width: 2, numbers: false, swatch: { fill: '#F0C89655', line: '#FFF7EC' } },
  attention: {
    fill: '#D9A066',
    fillOpacity: 0.22,
    line: '#D9A066',
    width: 3,
    numbers: false,
    swatch: { fill: '#D9A06655', line: '#D9A066' },
  },
  good: { fill: '#F3EDE6', fillOpacity: 0.1, line: '#F3EDE6', width: 2.5, numbers: false, swatch: { fill: '#F3EDE622', line: '#F3EDE6' } },
  outline: { fill: '#F3EDE6', fillOpacity: 0, line: '#F3EDE6', width: 2, numbers: false, swatch: { fill: '#00000000', line: '#F3EDE6' } },
  plots: { fill: '#F3EDE6', fillOpacity: 0.04, line: '#F3EDE6', width: 1.5, numbers: true, swatch: { fill: '#F3EDE611', line: '#F3EDE6' } },
  plot_groups: {
    fill: BY_GROUP('#E8743B', '#F0C896', '#F3EDE6'),
    fillOpacity: BY_GROUP(0.3, 0.12, 0.02),
    farFill: BY_GROUP(0.8, 0.4, 0.03),
    line: BY_GROUP('#FFF1E6', '#F0C896', '#F3EDE6'),
    width: BY_GROUP(2.5, 1, 1),
    numbers: true,
    swatch: { fill: '#E8743B88', line: '#FFF1E6' },
  },
  crop_map: {
    fill: BY_CROP,
    fillOpacity: ['case', ['==', ['get', 'crop'], 'unsure'], 0.04, 0.3],
    farFill: ['case', ['==', ['get', 'crop'], 'unsure'], 0.08, 0.85],
    line: BY_CROP,
    width: 2,
    numbers: true,
    swatch: { fill: '#F2C14E88', line: '#F2C14E' },
  },
  // Coloured by its plants a square metre; a plot without a number has only its line, and says why.
  plant_density: {
    fill: ['case', ['has', 'share'], BY_PLANTS, '#FFFFFF'] as ExpressionSpecification,
    fillOpacity: ['case', ['has', 'share'], 0.62, 0],
    closeFill: ['case', ['has', 'share'], 0.12, 0],
    line: '#FFFFFF',
    width: 1.5,
    numbers: true,
    swatch: { fill: '#4aa5b0', line: '#FFFFFF' },
  },
  // Plots with a problem are lit caramel far out; close in they stay lit (the rest of the photo is dimmed)
  // and the bare spots inside show red-orange, a colour nothing else on the photo uses.
  plot_flags: {
    fill: '#F2C14E',
    fillOpacity: ['case', FLAGGED, 0.05, 0.02],
    farFill: ['case', FLAGGED, 0.8, 0.03],
    line: ['case', FLAGGED, '#FFF1E6', '#F3EDE6'],
    width: ['case', FLAGGED, 2.5, 1],
    numbers: true,
    swatch: { fill: '#F2C14ECC', line: '#FFF1E6' },
  },
};
const SPOT_COLOUR = '#FF4D1A';

/** A paint value that goes from `far` (zoomed out) to `near` (zoomed in). */
function byZoom<T>(far: Paint<T>, near: Paint<T>): ExpressionSpecification {
  return ['interpolate', ['linear'], ['zoom'], FAR_ZOOM, far, NEAR_ZOOM, near] as ExpressionSpecification;
}

function fillByZoom(style: OverlayStyle): ExpressionSpecification {
  const near = byZoom(style.farFill ?? style.fillOpacity, style.fillOpacity);
  if (style.closeFill === undefined) return near;
  return [...(near as unknown[]), FADE_ZOOM, style.fillOpacity, CLOSE_ZOOM, style.closeFill] as unknown as ExpressionSpecification;
}

export function StatusLine({ card }: { card: DroneCard }) {
  // An answer says nothing about its state unless it is new, still being worked out, or not there.
  const answered = card.status === 'ready' || card.status === 'partly';
  if (answered && !card.new) return null;
  return (
    <span className="inline-flex items-center gap-1.5 text-[12px] font-semibold text-fg-soft">
      {card.new && (
        <span className="rounded-full bg-caramel px-1.5 py-px text-[10.5px] font-bold uppercase tracking-[0.04em] text-panel">New</span>
      )}
      {!answered && (
        <>
          <StatusIcon status={card.status} />
          {card.status_label}
        </>
      )}
    </span>
  );
}

function AddDocument({ layerId, upload }: { layerId: string; upload: NonNullable<DroneCardAnswer['upload']> }) {
  const add = useAddFarmRecord(layerId);
  const input = useRef<HTMLInputElement>(null);
  const result = add.data;
  return (
    <div className="flex flex-col gap-2">
      <input
        ref={input}
        type="file"
        accept={upload.accept}
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) add.mutate({ href: upload.href, file });
          e.target.value = '';
        }}
      />
      <button
        type="button"
        disabled={add.isPending}
        onClick={() => input.current?.click()}
        className="inline-flex items-center justify-center gap-2 min-h-11 px-4 rounded-[14px] text-[14px] font-semibold bg-caramel text-panel hover:bg-caramel-hi disabled:opacity-60 cursor-pointer"
      >
        {add.isPending ? <LoaderCircle className="size-4 animate-spin" /> : <FileUp className="size-4" />}
        {add.isPending ? 'Reading your document…' : upload.label}
      </button>
      {upload.takes && !result && <p className="m-0 text-center text-[13px] text-fg-muted">{upload.takes}</p>}
      {result && (
        <p className="m-0 text-[13px] leading-snug text-fg-soft">
          {result.kind === 'soil_report' && `Read ${result.soil_samples} soil samples.`}
          {result.kind === 'harvest_records' && `Read ${result.harvests} harvests.`}
          {result.kind === 'other' && 'This does not look like a soil report or harvest records; nothing was added to the answers.'}
          {result.warnings.length > 0 && ` Note: ${result.warnings.join(' ')}`}
        </p>
      )}
      {add.error && <Trouble>{add.error.message}</Trouble>}
    </div>
  );
}

/** The documents a card reads, each with a way to take it out. Removing is for good, so it asks once. */
function Documents({ layerId, documents }: { layerId: string; documents: NonNullable<DroneCardAnswer['documents']> }) {
  const remove = useRemoveFarmRecord(layerId);
  const [asking, setAsking] = useState<string | null>(null); // the document "Remove for good?" is showing for
  const sending = useRef(false);
  const small =
    'inline-flex min-h-11 shrink-0 cursor-pointer items-center px-2 text-[13px] underline disabled:opacity-60 pointer-fine:min-h-9';
  return (
    <div className="flex flex-col gap-1.5">
      <p className="m-0 text-[12px] font-semibold uppercase tracking-wide text-fg-muted">Your documents</p>
      <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
        {documents.map((doc) => (
          <li key={doc.id} className="rounded-[12px] border border-white/10 px-3 py-2">
            <div className="flex items-start justify-between gap-2">
              <span className="text-[13px] leading-snug">
                <span className="font-semibold">{doc.label}</span>
                <span className="block text-fg-soft">{doc.detail}</span>
              </span>
              {asking !== doc.id && (
                <button
                  type="button"
                  className={`${small} text-fg-soft`}
                  disabled={remove.isPending}
                  onClick={() => {
                    remove.reset();
                    setAsking(doc.id);
                  }}
                >
                  Remove
                </button>
              )}
            </div>
            {asking === doc.id && (
              <div className="mt-1 flex flex-wrap items-center gap-2">
                <span className="text-[13px]">
                  Remove this document for good? Its rows leave the answers and the fields they were linked to.
                </span>
                <button
                  type="button"
                  className={`${small} font-semibold text-bad`}
                  disabled={remove.isPending}
                  onClick={() => {
                    if (sending.current) return; // a second tap in the same instant sends nothing
                    sending.current = true;
                    remove.mutate(doc.href, {
                      onSuccess: () => setAsking(null),
                      onSettled: () => {
                        sending.current = false;
                      },
                    });
                  }}
                >
                  {remove.isPending ? 'Removing…' : 'Remove for good'}
                </button>
                <button
                  type="button"
                  className={`${small} text-fg-soft`}
                  disabled={remove.isPending}
                  onClick={() => {
                    remove.reset();
                    setAsking(null);
                  }}
                >
                  Keep
                </button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {remove.data && !remove.data.file_deleted && (
        <p className="m-0 text-[13px] text-fg-soft">
          The document is out of the answers and the fields. Its file could not be deleted from storage just now; Ingabe has noted it.
        </p>
      )}
      {remove.error && <Trouble>{remove.error.message}</Trouble>}
    </div>
  );
}

function FieldCheck({
  layerId,
  check,
  onGoTo,
}: {
  layerId: string;
  check: NonNullable<DroneCardAnswer['field_check']>;
  onGoTo: (lon: number, lat: number) => void;
}) {
  const save = useCheckPlot(layerId);
  return (
    <div className="flex flex-col gap-2 rounded-[18px] bg-panel border border-caramel/30 p-4">
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-[15px] font-bold text-fg">{check.title}</span>
        {check.checked > 0 && <span className="text-[12px] text-fg-muted tabular-nums">{check.checked} checked</span>}
      </div>
      <p className="m-0 text-[13px] leading-snug text-fg-muted">{check.detail}</p>
      {check.plots.map((plot) => {
        const busy = save.isPending && save.variables?.number === plot.number;
        return (
          <div key={plot.id} className="flex flex-col gap-2 pt-3 border-t border-white/[0.07] first-of-type:border-t-0">
            <button type="button" onClick={() => onGoTo(plot.lon, plot.lat)} className="flex items-center gap-3 text-left cursor-pointer">
              {plot.picture && (
                <img
                  src={plot.picture}
                  alt={`${plot.title} on the photo`}
                  loading="lazy"
                  className="size-14 shrink-0 rounded-[10px] object-cover border border-white/10 bg-raised"
                />
              )}
              <span className="flex flex-col min-w-0">
                <span className="text-[15px] font-semibold text-fg">{plot.title}</span>
                <span className="text-[13px] leading-snug text-fg-muted">{plot.detail}</span>
              </span>
            </button>
            <CropPicker
              where={plot.title}
              options={check.options}
              most={check.max_crops}
              saving={busy}
              disabled={save.isPending}
              onSave={(crops) => save.mutate({ href: check.href, number: plot.number, crops })}
            />
          </div>
        );
      })}
      {save.error && <Trouble>{save.error.message}</Trouble>}
    </div>
  );
}

function AnswerView({
  answer,
  plots,
  seen,
  layerId,
  onBack,
  onGoTo,
  onAskSage,
}: {
  answer: DroneCardAnswer;
  /** The answer's plots on the land: which one is lit, and how to go to one. */
  plots: ReturnType<typeof useAnswerPlots>;
  /** The places a close look saw, and which of them is open. */
  seen: ReturnType<typeof useSeenPlaces>;
  layerId: string;
  onBack: () => void;
  onGoTo: (lon: number, lat: number) => void;
  onAskSage: (prompt: string) => void;
}) {
  const mayEdit = useMayEdit();
  const heading = useCardFocus('answer', answer.id);
  const { look, plot_list: list } = answer; // the list of plots is the legend too
  const style = answer.overlay && !list ? OVERLAY_STYLE[answer.overlay.kind] : null;
  return (
    <div className="flex flex-col gap-4">
      <button
        type="button"
        onClick={onBack}
        className="self-start inline-flex items-center gap-1 min-h-11 pointer-fine:min-h-9 pr-3 pl-1 rounded-full text-[14px] font-semibold text-caramel hover:bg-white/5 cursor-pointer"
      >
        <ChevronLeft className="size-5" /> All answers
      </button>
      <div className="-mb-2 flex flex-col gap-1">
        <h3 ref={heading} tabIndex={-1} className="m-0 text-[14px] font-semibold leading-snug text-fg-muted">
          {answer.question}
        </h3>
        <StatusLine card={answer} />
      </div>

      {answer.overlay && style && !answer.overlay.legend_items && (
        <span className="self-start inline-flex items-center gap-2 rounded-full bg-white/[0.06] border border-white/10 px-3 py-1.5 text-[13px] font-semibold text-fg">
          <span
            className="inline-block h-3 w-4 rounded-[3px]"
            style={{ border: `2px solid ${style.swatch.line}`, background: style.swatch.fill }}
          />
          {answer.overlay.legend}
        </span>
      )}
      {!!answer.overlay?.legend_items?.length && (
        <div className="flex flex-col gap-1.5">
          <span className="text-[13px] font-semibold text-fg-muted">{answer.overlay.legend}</span>
          <div className="flex flex-wrap gap-1.5">
            {answer.overlay.legend_items.map((item) => {
              const colour = CROP_COLOURS[item.key] ?? UNSURE_COLOUR;
              return (
                <span
                  key={item.key}
                  className="inline-flex items-center gap-1.5 rounded-full bg-white/[0.06] border border-white/10 px-2.5 py-1 text-[12px] font-semibold text-fg"
                >
                  <span className="inline-block size-2.5 rounded-full" style={{ background: colour }} />
                  {item.label}
                  <span className="text-fg-muted tabular-nums">{item.count}</span>
                </span>
              );
            })}
          </div>
        </div>
      )}

      {answer.overlay?.spots && answer.overlay.spots.features.length > 0 && (
        <span className="self-start inline-flex items-center gap-2 rounded-full bg-white/[0.06] border border-white/10 px-3 py-1.5 text-[13px] font-semibold text-fg">
          <span className="inline-block h-3 w-4 rounded-[3px] border border-fg" style={{ background: SPOT_COLOUR }} />
          {answer.overlay.spots_legend}
        </span>
      )}

      {look && look.state !== 'ready' ? (
        <AskForCloseLook layerId={layerId} look={look} what={answer.what} />
      ) : (
        <AnswerBody answer={answer} onGoTo={onGoTo}>
          {list && (
            <PlotList
              list={list}
              coloured={answer.overlay?.kind === 'plant_density'}
              lit={plots.lit}
              onLight={plots.setLit}
              onOpen={plots.open}
            />
          )}
          {look && <SeenUpClose look={look} seen={seen} />}
        </AnswerBody>
      )}

      {mayEdit && answer.field_check && <FieldCheck layerId={layerId} check={answer.field_check} onGoTo={onGoTo} />}

      {mayEdit && answer.upload && <AddDocument layerId={layerId} upload={answer.upload} />}
      {answer.documents && answer.documents.length > 0 && <Documents layerId={layerId} documents={answer.documents} />}

      <AskSageChips asks={answer.ask_sage} onAsk={onAskSage} label="Ask Sage for more" />

      <AnswerDownloads downloads={answer.downloads} />

      <AnswerTerms terms={answer.terms} />
    </div>
  );
}

/** What this photo cannot tell: each reason once, with the questions it holds back. Until 2026-12-21 every one of those
 * questions was a card of its own, seven of them reading "Can't tell yet", one after the other. */
function CantTell({
  groups,
  unfolded,
  onOpen,
  onUnfold,
}: {
  groups: ReturnType<typeof deckQuestions>['later'];
  unfolded: boolean;
  onOpen: (id: string) => void;
  onUnfold: (unfolded: boolean) => void;
}) {
  return (
    <details className="group" open={unfolded} onToggle={(e) => onUnfold(e.currentTarget.open)}>
      <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between text-[14px] font-semibold text-fg-soft hover:text-fg [&::-webkit-details-marker]:hidden">
        What this photo can't tell
        <ChevronDown className="size-4 transition-transform group-open:rotate-180" aria-hidden="true" />
      </summary>
      <div className="flex flex-col gap-4 pt-1">
        {groups.map(({ why, cards }) => (
          <div key={why} className="flex flex-col">
            <p className="m-0 pb-1 text-[14px] leading-snug text-fg">{why}</p>
            {cards.map((card) => (
              <button
                key={card.id}
                type="button"
                data-answer={card.id}
                data-ph-capture-attribute-button={card.id}
                onClick={() => onOpen(card.id)}
                className="min-h-11 cursor-pointer text-left text-[13px] leading-snug pointer-fine:min-h-9 text-fg-muted hover:text-fg"
              >
                {card.question}
              </button>
            ))}
          </div>
        ))}
      </div>
    </details>
  );
}

/** One question of the list, with its answer in a line. */
function Question({ card, onOpen }: { card: DroneCard; onOpen: (id: string) => void }) {
  return (
    <button
      type="button"
      data-answer={card.id}
      data-ph-capture-attribute-button={card.id}
      onClick={() => onOpen(card.id)}
      className="flex w-full cursor-pointer items-center gap-3 border-b border-line py-3 pr-1 text-left last:border-b-0 hover:bg-white/[0.04]"
    >
      <span className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="text-[15px] font-semibold leading-snug text-fg">{card.question}</span>
        <span className="text-[13px] leading-snug text-fg-muted">{card.preview}</span>
        <StatusLine card={card} />
      </span>
      <ChevronRight className="size-4 shrink-0 text-fg-subtle" aria-hidden="true" />
    </button>
  );
}

const about = (photo: DroneDeck['photo'], question: string) => `About the drone photo "${photo.name}": ${question}`;
const cardsBase = (layerId: string) => `/api/layer/${encodeURIComponent(layerId)}`;

function DeckView({
  deck,
  asks,
  photos,
  layerId,
  unfolded,
  onPickPhoto,
  onOpen,
  onUnfold,
  onAskSage,
}: {
  deck: DroneDeck;
  /** Questions for Sage on this photo. */
  asks: AskSage[];
  photos: MapLayer[];
  layerId: string;
  /** Whether what the photo can't tell is unfolded. */
  unfolded: boolean;
  onPickPhoto: (id: string) => void;
  onOpen: (id: string) => void;
  onUnfold: (unfolded: boolean) => void;
  onAskSage: (prompt: string) => void;
}) {
  const { photo } = deck;
  const inDrawer = useInDrawer(); // the farm's name and place are then on the map, and Sage has a side of its own
  // A question of the reader's own goes to Sage on the map (the answer shows there) and is kept to learn from.
  const askOwn = (question: string) => {
    rememberAsked(cardsBase(layerId), question);
    onAskSage(about(photo, question));
  };
  const { answered, later } = deckQuestions(deck, useMayEdit());
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        {photos.length > 1 ? (
          <select
            aria-label="Drone photo"
            value={layerId}
            onChange={(e) => onPickPhoto(e.target.value)}
            className="max-w-full cursor-pointer bg-transparent pr-8 text-[21px] font-bold tracking-[-0.012em] text-fg focus-visible:outline-2 focus-visible:outline-caramel"
          >
            {photos.map((p) => (
              <option key={p.id} value={p.id} className="bg-panel text-base">
                {p.name}
              </option>
            ))}
          </select>
        ) : (
          !inDrawer && <h2 className="m-0 break-words text-[21px] font-bold leading-tight tracking-[-0.012em] text-fg">{photo.name}</h2>
        )}
        {!inDrawer && photo.place && <span className="text-[13px] text-fg-soft">{photo.place}</span>}
        <span className="text-[13px] text-fg-muted">{photo.summary}</span>
      </div>

      <div className="flex flex-col border-t border-line">
        {answered.map((card) => (
          <Question key={card.id} card={card} onOpen={onOpen} />
        ))}
      </div>

      {later.length > 0 && <CantTell groups={later} unfolded={unfolded} onOpen={onOpen} onUnfold={onUnfold} />}

      {!inDrawer && (
        <>
          <AskSageChips asks={asks} onAsk={onAskSage} label="Ask Sage" />
          <AskSageBox othersAsked={[]} onAsk={askOwn} />
        </>
      )}
    </div>
  );
}

/** Whether an answer shows something on the photo: outlines, or the places a close look saw. */
const onPhoto = (answer: DroneCardAnswer | null) => Boolean(answer?.overlay || answer?.look?.places.length);

/** Draws the open answer's outlines on the map. */
function useAnswerOverlay(map: MLMap | null, answer: DroneCardAnswer | null, bounds: [number, number, number, number] | null) {
  useEffect(() => {
    if (!map) return;
    const overlay = answer?.overlay ?? null;
    const apply = () => {
      try {
        // Under the reader's own fields, whichever was drawn first: while one is open the rest is dark, these plots too, and where
        // two names would lie on each other the plot found gives way.
        const own = outlineFill(OWN_FIELDS);
        const add = (layer: LayerSpecification) => map.addLayer(layer, map.getLayer(own) ? own : undefined);
        if (!map.getSource(SPOTLIGHT.source)) map.addSource(SPOTLIGHT.source, { type: 'geojson', data: EMPTY });
        if (!map.getLayer(SPOTLIGHT.fill))
          add({
            id: SPOTLIGHT.fill,
            type: 'fill',
            source: SPOTLIGHT.source,
            paint: { 'fill-color': '#0B0908', 'fill-opacity': 0.58 },
          });
        if (!map.getSource(SOURCE)) map.addSource(SOURCE, { type: 'geojson', data: EMPTY });
        if (!map.getLayer(LAYERS.fill)) add({ id: LAYERS.fill, type: 'fill', source: SOURCE, paint: {} });
        if (!map.getLayer(LAYERS.casing)) add({ id: LAYERS.casing, type: 'line', source: SOURCE, paint: {} });
        if (!map.getLayer(LAYERS.line)) add({ id: LAYERS.line, type: 'line', source: SOURCE, paint: {} });
        for (const { id, minzoom, maxzoom, words } of LABELS) {
          if (map.getLayer(id)) continue;
          add({
            id,
            type: 'symbol',
            source: SOURCE,
            minzoom,
            maxzoom,
            layout: {
              'text-field': words,
              'text-font': LABEL_FONT,
              'text-size': WORDS_SIZE,
              // where two would lie on each other, the count stays and the reason gives way
              'symbol-sort-key': ['case', ['has', 'share'], 0, 1],
              'symbol-placement': 'point',
              visibility: 'none',
            },
            paint: { 'text-color': '#FFF7EC', 'text-halo-color': '#0B0908', 'text-halo-width': 1.6 },
          });
        }
        if (!map.getSource(SPOTS.source)) map.addSource(SPOTS.source, { type: 'geojson', data: EMPTY });
        if (!map.getLayer(SPOTS.fill))
          add({
            id: SPOTS.fill,
            type: 'fill',
            source: SPOTS.source,
            paint: { 'fill-color': SPOT_COLOUR, 'fill-opacity': 0.9 },
          });
        if (!map.getLayer(SPOTS.line))
          add({
            id: SPOTS.line,
            type: 'line',
            source: SPOTS.source,
            paint: { 'line-color': '#FFF1E6', 'line-width': byZoom(0.4, 1.5) },
          });
        if (!map.getLayer(BADGE_LAYER))
          add({
            id: BADGE_LAYER,
            type: 'symbol',
            source: SOURCE,
            minzoom: BADGE_MIN_ZOOM,
            filter: ['has', 'badge'],
            layout: {
              'text-field': ['get', 'badge'],
              'text-font': LABEL_FONT,
              'text-size': 13,
              'text-offset': [0, -1.1],
              'symbol-placement': 'point',
            },
            paint: { 'text-color': '#140E0B', 'text-halo-color': '#F2C14E', 'text-halo-width': 3.5 },
          });
      } catch {
        map.once('idle', apply);
        return;
      }
      const style = overlay ? OVERLAY_STYLE[overlay.kind] : OVERLAY_STYLE.outline;
      map.setPaintProperty(LAYERS.fill, 'fill-color', style.fill);
      map.setPaintProperty(LAYERS.fill, 'fill-opacity', overlay ? fillByZoom(style) : 0);
      map.setPaintProperty(LAYERS.casing, 'line-color', '#0B0908');
      map.setPaintProperty(LAYERS.casing, 'line-width', byZoom(0, ['+', style.width, 2.5]));
      map.setPaintProperty(LAYERS.casing, 'line-opacity', 0.45);
      map.setPaintProperty(LAYERS.line, 'line-color', style.line);
      map.setPaintProperty(LAYERS.line, 'line-width', byZoom(['*', style.width, 0.3], style.width));
      for (const { id } of LABELS) map.setLayoutProperty(id, 'visibility', overlay && style.numbers ? 'visible' : 'none');
      (map.getSource(SOURCE) as GeoJSONSource).setData(overlay?.geojson ?? EMPTY);
      (map.getSource(SPOTLIGHT.source) as GeoJSONSource).setData(overlay?.spotlight ?? EMPTY);
      (map.getSource(SPOTS.source) as GeoJSONSource).setData(overlay?.spots ?? EMPTY);
    };
    apply();
    map.on('style.load', apply);
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
      try {
        for (const id of [SOURCE, SPOTLIGHT.source, SPOTS.source]) (map.getSource(id) as GeoJSONSource | undefined)?.setData(EMPTY);
      } catch {
        /* style mid-reload */
      }
    };
  }, [map, answer]);

  // Bring the photo into view when an answer that shows something on it opens: not again when the same answer refreshes, or is
  // there again after a look at Fields.
  const open = answer && onPhoto(answer) ? answer.id : null;
  const seen = useRef<string | null>(null);
  useEffect(() => {
    if (!map || !bounds || open === seen.current) return;
    seen.current = open;
    if (open) map.fitBounds(bounds, { padding: panelPadding(), maxZoom: OPENING_MAX_ZOOM, duration: 800 });
  }, [map, open, bounds]);
}

const ANSWERED: DroneCard['status'][] = ['ready', 'partly'];

/** What the hidden panel's button says: how many answers wait on this photo, and the questions they answer (new ones
 * first), so a reader sees what they would get before they click. */
export function waitingOnPhoto(cards: DroneCard[] | null): { label: string; teasers: PanelTeaser[] } {
  if (!cards) return { label: 'Reading your photo', teasers: [] };
  const fresh = cards.filter((c) => c.new);
  const answered = cards.filter((c) => ANSWERED.includes(c.status) && !c.must_ask);
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
  const label = fresh.length
    ? `${plural(fresh.length, 'new answer')} on this photo`
    : answered.length
      ? `${plural(answered.length, 'answer')} ready on this photo`
      : `${plural(cards.length, 'question')} about this photo`;
  // Under "answers ready" show only questions that have one; the rest wait in the panel.
  const order = fresh.length || answered.length ? [...fresh, ...answered.filter((c) => !c.new)] : cards;
  return { label, teasers: order.slice(0, 4).map((c) => ({ id: c.id, text: c.question })) };
}

/** Tells the map whether an answer is drawn on the photo, and that none is once the cards are gone. */
export function useAnswerOnPhoto(drawn: boolean, tell?: (drawn: boolean) => void) {
  useEffect(() => {
    tell?.(drawn);
    return () => tell?.(false);
  }, [drawn, tell]);
}

export function DroneCards({
  map,
  layers,
  hiddenLayerIDs,
  historyOpen,
  chatsHidden = false,
  onAskSage,
  onAnswerOnPhoto,
  fieldInUse = false,
  fieldAtWork = null,
  onPlotPicked,
  onPlotMoving,
  onAsks,
  landDay = null,
  parcelsNumbered = false,
  parcelOpen = null,
  onParcelTaken,
  offer,
  asked = null,
  onAskedTaken,
}: {
  map: MLMap | null;
  layers: MapLayer[];
  hiddenLayerIDs: string[];
  /** "Previous chats" is open; below xl it covers the right side of the map, so the cards step aside. */
  historyOpen: boolean;
  /** The chats panel is hidden; its "Chats" button takes the top-right corner, so the cards sit below it. */
  chatsHidden?: boolean;
  /** Sends a question to Sage in the chat. */
  onAskSage: (prompt: string) => void;
  /** An answer is drawn on the photo (true) or taken off it (false): whatever else lies on the photo steps aside. */
  onAnswerOnPhoto?: (drawn: boolean) => void;
  /** One of the reader's own fields is picked or being outlined: its card has the drawer, not the plots found. */
  fieldInUse?: boolean;
  /** What the reader is doing with that field on the photo: while its line is there, the plots found step off the land. */
  fieldAtWork?: FieldWork;
  /** Told the plot whose card is open in Fields, for the map's question box, as FieldTaps tells the picked field. */
  onPlotPicked?: (plot: PickedLand | null) => void;
  /** Told true while that plot's line is being moved: whatever else is on the map steps aside. */
  onPlotMoving?: (moving: boolean) => void;
  /** Told the questions for Sage on this photo, for Sage's own side; null when there are none to offer. */
  onAsks?: (asks: AskSage[] | null) => void;
  /** The day a person chose for the map of the land, with its photo's plots on that day; null: their newest. */
  landDay?: Pick<LandDay, 'photo' | 'fields'> | null;
  /** The registered parcels carry their numbers on the map. */
  parcelsNumbered?: boolean;
  /** The registered parcel that was opened by a tap, its number or Sage. In Fields one that this photo goes by has its card here, and
   * no second one of the register's: told once it is taken. */
  parcelOpen?: string | null;
  onParcelTaken?: () => void;
  /** The map's question box: where it lists the questions this photo answers, what is typed in it, and what to do when
   * one of them is taken. */
  offer?: { slot: HTMLElement | null; typed: string; onTaken: () => void };
  /** The card Sage answered from in the chat: it is opened, and what it shows is drawn on the photo. Told once it is, so that it
   * does not come back after the reader has closed it. */
  asked?: AnswerCard | null;
  onAskedTaken?: () => void;
}) {
  const openTool = useOpenTool();
  const mayEdit = useMayEdit();
  const inFields = useActiveTool() === 'fields';
  const photos = useMemo(() => layers.filter((l) => l.type === 'raster' && !hiddenLayerIDs.includes(l.id)), [layers, hiddenLayerIDs]);
  const [layerId, setLayerId] = useState<string | null>(null);
  const [openCard, setOpenCard] = useState<string | null>(null);
  // What the reader unfolded stays so when they come back from a card: "What this photo can't tell", every plot.
  const [unfolded, setUnfolded] = useState(false);
  const [allPlots, setAllPlots] = useState(false);
  useCardPlace('questions', openCard);
  const [collapsed, setCollapsed] = useCollapsed(COLLAPSED_KEY);

  // Follow the photos on the map: keep the chosen one while it is shown, else the first.
  useEffect(() => {
    if (!photos.some((p) => p.id === layerId)) {
      setLayerId(photos[0]?.id ?? null);
      setOpenCard(null);
    }
  }, [photos, layerId]);

  const [askedPlot, setAskedPlot] = useState<AnswerCard | null>(null);
  useEffect(() => {
    if (!asked || !photos.some((p) => p.id === asked.layer_id)) return;
    setLayerId(asked.layer_id);
    setOpenCard(asked.card_id);
    setAskedPlot(asked);
    setCollapsed(false);
    onAskedTaken?.();
  }, [asked, photos, setCollapsed, onAskedTaken]);

  const deck = useDroneDeck(layerId, 0); // 0: the server picks the day's wording
  // The answer is asked with the deck's own seed, so its question reads the same.
  const answer = useDroneCardAnswer(layerId, openCard, deck.data?.seed ?? 0);
  // In Fields every plot found is on the land and in the list there, instead of the answer that is open. Nothing draws
  // itself unasked: they come with the drawer and go with it.
  const showsPlots = inFields && deck.data && fieldAtWork !== 'line';
  const found = useDroneCardAnswer(layerId, showsPlots ? 'field_outlines' : null, deck.data?.seed ?? 0).data;
  // The plot whose card is open there, and whether its line is being moved.
  const [plot, setPlot] = useState<{ number: number | null; moving: boolean }>({ number: null, moving: false });
  const pickPlot = useCallback((number: number | null) => setPlot({ number, moving: false }), []);
  useEffect(() => {
    if (fieldInUse) pickPlot(null); // one piece of land at a time
  }, [fieldInUse, pickPlot]);
  // biome-ignore lint/correctness/useExhaustiveDependencies: another photo has other plots
  useEffect(() => pickPlot(null), [layerId, pickPlot]);
  const landKind = landOnPhoto(layers, hiddenLayerIDs, layerId);
  const landFigures = figuresOf(landDay, layerId);
  const land = useMemo(
    () => onLand(found ?? null, plot.moving ? plot.number : null, landKind, landFigures, parcelsNumbered),
    [found, plot, landKind, landFigures, parcelsNumbered],
  );
  const drawn = inFields ? land : collapsed ? null : (answer.data ?? null);
  useAnswerOverlay(map, drawn, inFields ? null : (deck.data?.photo.bounds ?? null));
  const plots = useAnswerPlots(map, drawn, inFields ? { picked: plot.number, onPick: plot.moving || fieldAtWork ? null : pickPlot } : null);
  const toPlot = plots.open;
  useEffect(() => {
    if (!askedPlot || (askedPlot.card_id === openCard && answer.data?.id !== openCard)) return;
    // closed before its answer came: the plot is not looked for on the next card
    if (askedPlot.card_id === openCard && askedPlot.plot !== null) toPlot(askedPlot.plot);
    setAskedPlot(null);
  }, [askedPlot, answer.data, openCard, toPlot]);
  const itsOwn = inFields && parcelOpen && !fieldAtWork ? notOwn(found).find((row) => row.upi === parcelOpen)?.number : undefined;
  const took = useRef<string | null>(null);
  useEffect(() => {
    if (!parcelOpen) took.current = null;
    if (itsOwn === undefined || took.current === parcelOpen) return;
    took.current = parcelOpen;
    toPlot(itsOwn);
    onParcelTaken?.();
  }, [parcelOpen, itsOwn, toPlot, onParcelTaken]);
  const seen = useSeenPlaces(map, answer.data?.look?.places, !inFields && !collapsed && !fieldAtWork);
  const open = inFields ? notOwn(found).find((row) => row.number === plot.number) : undefined;
  const openName = open?.name ?? null;
  const at = open && found?.overlay?.geojson.features.find((f) => f.properties?.number === open.number)?.properties;
  const openAbout =
    open && at && deck.data
      ? `About ${open.called}, ${open.upi ? 'a registered parcel' : 'a plot Ingabe found'} on the drone photo "${deck.data.photo.name}" (${open.upi ? `land register number ${open.upi}` : 'not a field I outlined'}; ${open.value}, centred at latitude ${at.lat}, longitude ${at.lon}):`
      : null;
  const [openLon, openLat] = at ? [Number(at.lon), Number(at.lat)] : [0, 0];
  const [openFacts, openNumber] = [open?.facts, open?.number];
  useEffect(() => {
    const picked = openName && openAbout && layerId;
    const close = () => setPlot((now) => (now.number === openNumber && !now.moving ? { number: null, moving: false } : now));
    onPlotPicked?.(picked ? { name: openName, about: openAbout, at: [openLon, openLat], photo: layerId, facts: openFacts, close } : null);
    return () => onPlotPicked?.(null);
  }, [openName, openAbout, openLon, openLat, layerId, openFacts, openNumber, onPlotPicked]);
  const movingPlot = Boolean(open && plot.moving);
  useEffect(() => {
    onPlotMoving?.(movingPlot);
    return () => onPlotMoving?.(false);
  }, [movingPlot, onPlotMoving]);
  // The one thing asked is what the photo shows: while an answer is on it, the reader's own outlines are not.
  useAnswerOnPhoto(!inFields && onPhoto(drawn), onAnswerOnPhoto);

  const othersAsked = useOthersAsked(layerId && deck.data ? cardsBase(layerId) : null).data;
  const asks = useMemo(
    () =>
      deck.data
        ? [...deck.data.ask_sage, ...(othersAsked?.questions ?? []).map((q) => ({ label: q, prompt: about(deck.data.photo, q) }))]
        : null,
    [deck.data, othersAsked],
  );
  useEffect(() => {
    onAsks?.(asks);
    return () => onAsks?.(null);
  }, [asks, onAsks]);

  // A photo the cards cannot read because its file does not name its bands: the reader is asked which is which.
  const bands = usePhotoBands(layerId, deck.error?.status === 422);
  const askBands = deck.error?.status === 422 && !!bands.data && (bands.data.needs_names || bands.data.working);
  // Once the names are written the photo can be read: ask for its cards again (the deck is still holding its 422).
  const bandsNamed = deck.error?.status === 422 && !!bands.data && !bands.data.needs_names && !bands.data.working;
  const queryClient = useQueryClient();
  useEffect(() => {
    if (bandsNamed) queryClient.invalidateQueries({ queryKey: ['drone-cards', layerId] });
  }, [bandsNamed, layerId, queryClient]);

  // A photo the cards cannot read for another reason (not a raster, too few bands) shows no panel.
  if (!layerId || (deck.error && [400, 404, 422].includes(deck.error.status) && !askBands)) return null;

  const waiting = waitingOnPhoto(deck.data?.for_you ?? null);
  const offered =
    offer?.slot && deck.data
      ? createPortal(
          suggested(
            deckQuestions(deck.data, mayEdit).answered,
            offer.typed,
            deck.data.for_you.map((card) => card.id),
          ).map((card) => (
            <button
              key={card.id}
              type="button"
              onClick={() => {
                offer.onTaken();
                setOpenCard(card.id);
                openTool?.('questions');
              }}
              className="min-h-11 cursor-pointer rounded-[12px] px-3.5 py-2 text-left text-[14px] leading-snug text-fg hover:bg-white/10 focus-visible:bg-white/10"
            >
              {card.question}
            </button>
          )),
          offer.slot,
        )
      : null;
  return (
    <>
      {offered}
      {found && !fieldInUse && (
        <ToolSlot tool="fields">
          <FoundLand
            map={map}
            layerId={layerId}
            found={found}
            all={allPlots}
            onAll={setAllPlots}
            lit={plots.lit}
            onLight={plots.setLit}
            picked={plot.number}
            onPick={pickPlot}
            onOpen={plots.open}
            moving={plot.moving}
            onMoving={(moving) => setPlot({ number: plot.number, moving })}
            onAsk={(question) => onAskSage(`${openAbout} ${question}`)}
          />
        </ToolSlot>
      )}
      <CardsPanel
        ariaLabel="Answers for this drone photo"
        hideLabel="Hide the answers"
        collapsed={collapsed}
        collapsedLabel={waiting.label}
        teasers={waiting.teasers}
        onTeaser={(id) => {
          setOpenCard(id);
          setCollapsed(false);
        }}
        onCollapsedChange={setCollapsed}
        historyOpen={historyOpen}
        belowChatsButton={chatsHidden}
      >
        {deck.isPending && <p className="m-0 py-6 text-[15px] text-fg-soft">Ingabe is looking at your photo…</p>}
        {deck.error?.status === 409 && (
          <p className="m-0 py-6 text-[15px] text-fg-soft">The photo is still being prepared. The answers will appear when it is ready.</p>
        )}
        {askBands && bands.data && <PhotoBandsForm layerId={layerId} bands={bands.data} />}
        {deck.error && deck.error.status !== 409 && !askBands && <Trouble className="py-6 text-[15px]">{deck.error.message}</Trouble>}
        {deck.data && !openCard && (
          <DeckView
            deck={deck.data}
            asks={asks ?? []}
            photos={photos}
            layerId={layerId}
            onPickPhoto={(id) => {
              setLayerId(id);
              setOpenCard(null);
            }}
            unfolded={unfolded}
            onOpen={setOpenCard}
            onUnfold={setUnfolded}
            onAskSage={onAskSage}
          />
        )}
        {openCard && answer.isPending && <p className="m-0 py-6 text-[15px] text-fg-soft">Working out the answer…</p>}
        {openCard && answer.error && (
          <NoAnswer card={openCard} why={answer.error.message} back="All answers" onBack={() => setOpenCard(null)} />
        )}
        {openCard && answer.data && (
          <AnswerView
            answer={answer.data}
            plots={plots}
            seen={seen}
            layerId={layerId}
            onBack={() => setOpenCard(null)}
            onGoTo={(lon, lat) => map?.flyTo({ center: [lon, lat], zoom: 18.5, offset: panelOffset(), duration: 900 })}
            onAskSage={onAskSage}
          />
        )}
      </CardsPanel>
    </>
  );
}
