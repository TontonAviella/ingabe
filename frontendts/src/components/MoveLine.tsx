import type { Map as MLMap } from 'maplibre-gl';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Trouble } from '@/components/Trouble';
import { type Corner, measureMovedLine } from '@/hooks/useFieldTaps';
import { movingLine, useLineMove } from '@/hooks/useLineMove';
import { PICKED_COLOUR, useOutlines } from '@/hooks/useOutlines';
import { hectares } from '@/lib/hectares';
import { PLAIN, STRONG } from '@/lib/landButtons';
import type { ServerError } from '@/lib/serverError';
import { showOutline } from '@/lib/showOutline';

/** The line of a field or a plot that is on the map, moved to its true edge: it carries a dot on each corner, the server
 * measures it as it moves, and nothing changes until it is kept. */
export function MoveLine({
  map,
  layerId,
  name,
  outline,
  areaHa,
  areaSaid,
  centre,
  onKeep,
  onClose,
}: {
  map: MLMap | null;
  layerId: string;
  name: string;
  outline: GeoJSON.Polygon;
  /** null: not known, and said once the line is moved. */
  areaHa: number | null;
  /** Its size as the card says it; the moved line's is said in the same unit. */
  areaSaid: string;
  centre: [number, number];
  /** Resolves once the line is kept and the map shows it; rejects with the server's reason. */
  onKeep: (line: Corner[]) => Promise<unknown>;
  onClose: () => void;
}) {
  const [was] = useState(outline); // the line as it was when the reader took hold of it, whatever is read meanwhile
  const [saving, setSaving] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const measure = useMemo(() => (moved: Corner[]) => measureMovedLine(layerId, { was }, moved), [layerId, was]);
  const { shape, ring, area, canUndo, start, undoLast } = useLineMove({ map, on: !saving, measure, say: setProblem });
  const heading = useRef<HTMLHeadingElement>(null);
  // biome-ignore lint/correctness/useExhaustiveDependencies: the line is taken hold of once
  useEffect(() => {
    heading.current?.focus(); // the button that brought the reader here is gone
    start(was.coordinates[0].slice(0, -1) as Corner[], areaHa);
    showOutline(map, was, centre);
  }, []);
  const drawn = useMemo<GeoJSON.FeatureCollection | null>(
    () => shape && { type: 'FeatureCollection', features: movingLine(shape, PICKED_COLOUR) },
    [shape],
  );
  useOutlines(map, 'move-line', drawn);

  const keep = () => {
    if (!ring) return;
    setSaving(true);
    onKeep(ring).then(onClose, (error: ServerError) => {
      setProblem(error.message);
      setSaving(false);
    });
  };
  return (
    <div className="flex flex-col gap-3">
      <h3 ref={heading} tabIndex={-1} className="m-0 flex items-baseline justify-between gap-3 text-[17px] leading-snug font-semibold">
        {name}
        <span className="shrink-0 text-[14px] text-fg-soft tabular-nums">{area === null ? '' : hectares(area, areaSaid)}</span>
      </h3>
      <p role="status" className="m-0 text-[14px] leading-snug">
        {saving ? 'Keeping the line…' : 'Drag a dot to the true corner. Drag the line itself to add a corner.'}
      </p>
      <div className="flex flex-wrap gap-2">
        <button type="button" className={STRONG} disabled={saving || !canUndo || area === null} onClick={keep}>
          Keep this line
        </button>
        <button type="button" className={PLAIN} disabled={saving || !canUndo} onClick={undoLast}>
          Undo last
        </button>
        <button type="button" className={PLAIN} disabled={saving} onClick={onClose}>
          Cancel
        </button>
      </div>
      {problem && <Trouble>{problem}</Trouble>}
    </div>
  );
}
