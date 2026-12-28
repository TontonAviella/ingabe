import type { Map as MLMap } from 'maplibre-gl';
import { useState } from 'react';
import { toast } from 'sonner';
import { Trouble } from '@/components/Trouble';
import { ANSWER_PICKED } from '@/hooks/useAnswerPlots';
import { type DroneCardAnswer, type PlotListData, type PutRight, useCheckPlot, usePutRight } from '@/hooks/useDroneCards';
import { useFieldYear } from '@/hooks/useFieldYear';
import { useFieldParcels } from '@/hooks/useParcels';
import { useSpotlight } from '@/hooks/useSpotlight';
import { TEXT_BUTTON } from '@/lib/landButtons';
import { figureOn } from '@/lib/landMaps';
import { useMayEdit } from '@/lib/mayEdit';
import type { ServerError } from '@/lib/serverError';
import { LandCard, landAbout, landFacts } from './LandCard';
import { MoveLine } from './MoveLine';
import { FoundPlots } from './PlotList';

// The plots Ingabe found, in Fields: their list, the card of the one picked, and its line while a person moves it. What a
// person puts right here wins over what Ingabe drew, in every answer (docs/rules/PLOT_CORRECTIONS_RULES.md).

type Row = PlotListData['rows'][number];

/** The plots this part of Fields lists and draws: the fields people outlined among them come from their own panel. */
export const notOwn = (found: DroneCardAnswer | null | undefined): Row[] => (found?.plot_list?.rows ?? []).filter((row) => !row.field_id);

/** A plot's line, for a person to move. A plot that a field was drawn across is in pieces, the largest first: the line is
 * that one's, and the others stay where they are (plot_corrections._moved keeps them). */
const lineOf = ({ geometry }: GeoJSON.Feature): GeoJSON.Polygon | null =>
  geometry.type === 'MultiPolygon'
    ? { type: 'Polygon', coordinates: geometry.coordinates[0] }
    : geometry.type === 'Polygon'
      ? geometry
      : null;
const besideItsLine = (plot: GeoJSON.Feature): GeoJSON.Feature[] =>
  plot.geometry.type === 'MultiPolygon'
    ? [{ ...plot, geometry: { type: 'MultiPolygon', coordinates: plot.geometry.coordinates.slice(1) } }]
    : [];

/** The found plots as the land shows them in Fields: without the reader's own fields, which that panel draws itself, and
 * without the line that is being moved. `kind`: the map of the land that shows; each plot then carries its own figure on it.
 * `numbered`: the parcels carry their numbers on the map themselves (ParcelLines), and none is written twice. */
export function onLand(
  found: DroneCardAnswer | null,
  moving: number | null,
  kind: string | null = null,
  days: Record<string, string> | null = null,
  numbered = false,
): DroneCardAnswer | null {
  if (!found?.overlay) return found;
  const shown = new Set(notOwn(found).map((row) => row.number));
  const figures = new Map(notOwn(found).map((row) => [row.number, figureOn(row.facts, kind, days)]));
  const { geojson } = found.overlay;
  const features = geojson.features
    .filter((f) => shown.has(f.properties?.number))
    .map((f) => {
      const said = figures.get(f.properties?.number);
      const more = { ...(said && { said }), ...(numbered && f.properties?.parcel && { numbered }) };
      return Object.keys(more).length ? { ...f, properties: { ...f.properties, ...more } } : f;
    })
    .flatMap((f) => (f.properties?.number === moving ? besideItsLine(f) : [f]));
  return { ...found, overlay: { ...found.overlay, geojson: { ...geojson, features } } };
}

function TakenOff({ layerId, right }: { layerId: string; right: PutRight }) {
  const put = usePutRight(layerId);
  if (!right.taken_off.length) return null;
  return (
    <div className="flex flex-col">
      <span className="text-[13px] text-fg-muted">Taken off, in no answer:</span>
      {right.taken_off.map(({ number, name }) => (
        <span key={number} className="flex items-center justify-between gap-3 text-[14px]">
          {name}
          <button
            type="button"
            className={TEXT_BUTTON}
            disabled={put.isPending}
            onClick={() => put.mutate({ href: right.href, number, off: false })}
          >
            Put it back
          </button>
        </span>
      ))}
      {put.error && <Trouble>{put.error.message}</Trouble>}
    </div>
  );
}

/** The way back to the line Ingabe drew, kept under the person's. */
function IngabesLine({ onUse }: { onUse: () => Promise<unknown> }) {
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  return (
    <div>
      <button
        type="button"
        className={`${TEXT_BUTTON} -ml-2`}
        disabled={saving}
        onClick={() => {
          setSaving(true);
          onUse()
            .then(
              () => setProblem(null),
              (error: ServerError) => setProblem(error.message),
            )
            .finally(() => setSaving(false));
        }}
      >
        Use Ingabe's line again
      </button>
      {problem && <Trouble>{problem}</Trouble>}
    </div>
  );
}

export function FoundLand({
  map,
  layerId,
  found,
  all,
  onAll,
  lit,
  onLight,
  picked,
  onPick,
  onOpen,
  moving,
  onMoving,
  onAsk,
}: {
  map: MLMap | null;
  layerId: string;
  found: DroneCardAnswer;
  /** Whether the whole list is unfolded. */
  all: boolean;
  onAll: (all: boolean) => void;
  lit: number | null;
  onLight: (number: number | null) => void;
  /** The plot whose card is open. */
  picked: number | null;
  onPick: (number: number | null) => void;
  /** Goes to a plot of the list and picks it. */
  onOpen: (number: number) => void;
  /** The picked plot's line is being moved. */
  moving: boolean;
  onMoving: (moving: boolean) => void;
  onAsk: (question: string) => void;
}) {
  const put = usePutRight(layerId);
  const check = useCheckPlot(layerId);
  const mayEdit = useMayEdit();
  const right = (mayEdit && found.put_right) || null;
  const rows = notOwn(found);
  const plot = rows.find((row) => row.number === picked) ?? null;
  const land = plot && found.overlay?.geojson.features.find((f) => f.properties?.number === plot.number);
  const through = useFieldYear(layerId, land?.geometry);
  const parcels = useFieldParcels(map, 'plot-parcels', layerId, land?.geometry, !moving);
  useSpotlight(map, land && !moving ? (land.geometry as GeoJSON.Polygon | GeoJSON.MultiPolygon) : null, ANSWER_PICKED);
  if (!plot || !land)
    return (
      <FoundPlots photo={layerId} said={found.what} rows={rows} all={all} onAll={onAll} lit={lit} onLight={onLight} onOpen={onOpen}>
        {right && <TakenOff layerId={layerId} right={right} />}
      </FoundPlots>
    );
  const { number } = plot;
  const { called } = plot;
  const line = moving ? lineOf(land) : null;
  const inPieces = land.geometry.type === 'MultiPolygon';
  // done at a tap and as easily undone, so nothing is asked first
  const takeOff = async ({ href }: PutRight) => {
    await put.mutateAsync({ href, number, off: true });
    onPick(null);
    const putBack = () => put.mutateAsync({ href, number, off: false }).catch((error: ServerError) => toast.error(error.message));
    toast(`${called} is out of every answer now.`, { action: { label: 'Put it back', onClick: putBack } });
  };
  return (
    <section aria-label={plot.name} className="order-first mx-1 flex flex-col text-fg">
      {line ? (
        <MoveLine
          map={map}
          layerId={layerId}
          name={inPieces ? `${plot.name}, its largest piece` : plot.name}
          outline={line}
          areaHa={inPieces ? null : land.properties?.area_ha}
          areaSaid={plot.value}
          centre={[land.properties?.lon, land.properties?.lat]}
          onKeep={(moved) => put.mutateAsync({ href: right?.href ?? '', number, line: moved })}
          onClose={() => onMoving(false)}
        />
      ) : (
        <LandCard
          key={number}
          photo={layerId}
          name={plot.name}
          called={called}
          about={landAbout(plot.facts, plot.value)}
          aboutNote={plot.size_note}
          known={landFacts(plot.facts, {
            countedByItself: right?.counted_by_itself,
            counting: plot.counting,
            through,
            parcels,
          })}
          through={through}
          crops={right && { options: right.crops, most: right.most_crops, named: plot.facts?.crops ?? [] }}
          ownName={plot.own_name ?? null}
          nameNote={`It stays ${called} too.`}
          off={{ button: plot.upi ? 'No farm land' : 'Not a field' }}
          back={plot.upi ? 'All land' : undefined}
          onBack={() => onPick(null)}
          onCrops={right ? (crops) => check.mutateAsync({ href: `${right.href}/check`, number, crops }) : undefined}
          onMoveLine={right?.lines ? () => onMoving(true) : undefined}
          onName={right ? (name) => put.mutateAsync({ href: right.href, number, name }) : undefined}
          onTakeOff={right ? () => takeOff(right) : undefined}
          onAsk={mayEdit ? onAsk : undefined}
        >
          {right && plot.line_moved && <IngabesLine onUse={() => put.mutateAsync({ href: right.href, number, line: null })} />}
        </LandCard>
      )}
    </section>
  );
}
