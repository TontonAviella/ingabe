import type { MapMouseEvent, MapTouchEvent, Map as MLMap } from 'maplibre-gl';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { Corner, MovedLine, Place } from '@/hooks/useFieldTaps';
import { fewCorners, grabbed, merged } from '@/lib/cornerEdit';
import type { ServerError } from '@/lib/serverError';
import { inside, type Pixel } from '@/lib/traceEdge';

// Moving an outline's line: the outline shows a dot on each of its corners; the reader drags a dot (a press within GRAB_PX
// of it) to the true corner and lets go anywhere, and the sides that meet there stay straight. A press on a side
// away from the dots makes a corner there (lib/cornerEdit). The server measures each new line, tidies a loop too small
// to see, and says why a line is no outline.
const GRAB_PX = 28; // a finger is wide: a press this close to a dot or the line takes hold of it
const PULL_START_PX = 3; // a press that moves less than this is not a pull
const MERGE_PX = 12; // a corner let go this close to its neighbour is removed
const MOST_HANDLES = 24; // an outline to drag by hand has no more corners than this
const CORNER_TOLERANCE_M = 1.0; // a point this close to a straight side is not a corner

/** The outline's corners to drag: the model draws hundreds of small steps, a field has a handful of corners. An
 * outline that already has few (one the reader has moved) is its own corners. The corners are the ring's own. */
export function handles(ring: Corner[]): Corner[] {
  if (ring.length <= MOST_HANDLES) return ring;
  const east = 111_320 * Math.cos((ring[0][1] * Math.PI) / 180);
  const metres = ring.map((c, i) => ({ x: c[0] * east, y: c[1] * 110_540, i }));
  return fewCorners(metres, CORNER_TOLERANCE_M, MOST_HANDLES).map((m) => ring[m.i]);
}

/** A line being moved, as useOutlines draws it: the outline and a dot on each of its corners. */
export function movingLine(ring: Corner[], colour: string): GeoJSON.Feature[] {
  return [
    { type: 'Feature', geometry: { type: 'Polygon', coordinates: [[...ring, ring[0]]] }, properties: { colour, width: 5 } },
    ...handles(ring).map((corner) => ({
      type: 'Feature' as const,
      geometry: { type: 'Point' as const, coordinates: corner },
      properties: { kind: 'corner', colour },
    })),
  ];
}

export interface LineMove {
  /** The corners of the line; null: no line is being moved. */
  ring: Corner[] | null;
  /** The hectares the server gives this line; null while it is not measured, or is no outline. */
  area: number | null;
  /** Something was dragged that "Undo last" can take back. */
  canUndo: boolean;
  /** Starts from this outline, with its size when that is known. */
  start: (ring: Corner[], area: number | null) => void;
  undoLast: () => void;
  /** Lets go of the line and of everything dragged. */
  drop: () => void;
}

/** The line of one outline, moved by its corners while `on`. `measure` asks the server for the size of a line; `say` is
 * told why a line is no outline, and null once it is one again. */
export function useLineMove({
  map,
  on,
  keep = null,
  measure,
  say,
}: {
  map: MLMap | null;
  on: boolean;
  /** A place that must stay inside the line (the reader's first tap), when there is one. */
  keep?: Place | null;
  measure: ((moved: Corner[]) => Promise<MovedLine>) | null;
  say: (problem: string | null) => void;
}): LineMove {
  const [ring, setRing] = useState<Corner[] | null>(null);
  const [area, setArea] = useState<number | null>(null);
  const [undo, setUndo] = useState<Corner[][]>([]); // the outline before each pull, latest last
  const ringRef = useRef<Corner[] | null>(null);
  ringRef.current = ring;
  const measuring = useRef(0); // the latest request to measure a line

  const ask = useCallback(
    (corners: Corner[]) => {
      if (!measure) return;
      setArea(null); // not measured yet: keeping it waits for the server's answer on this line
      const asked = ++measuring.current; // an answer for an earlier line, arriving late, is not this line's
      measure(corners)
        .then((answer) => {
          if (asked !== measuring.current) return;
          // a pull can slip the line a hair past itself at a tight bend; the server cuts such loops away and the
          // tidied line is the one shown and kept. The reader is never asked to repair a crossing.
          if (answer.tidied) setRing(answer.geometry.coordinates[0].slice(0, -1) as Corner[]);
          setArea(answer.area_ha);
          say(null);
        })
        .catch((error: ServerError) => {
          if (asked !== measuring.current) return;
          setArea(null);
          say(error.message);
        });
    },
    [measure, say],
  );

  const start = useCallback((from: Corner[], itsArea: number | null) => {
    setRing(from);
    setArea(itsArea);
    setUndo([]);
  }, []);
  const drop = useCallback(() => {
    measuring.current += 1; // a size still on its way belongs to the line being dropped
    setRing(null);
    setArea(null);
    setUndo([]);
  }, []);
  const undoLast = useCallback(() => {
    const earlier = undo.at(-1);
    if (!earlier) return;
    setUndo(undo.slice(0, -1));
    setRing(earlier);
    ask(earlier);
  }, [undo, ask]);

  // The corners live here while the reader drags one.
  const moving = on && ring !== null;
  useEffect(() => {
    if (!map || !moving) return;
    let pull: {
      before: Corner[]; // the outline as it was, for Undo
      shape: Corner[]; // its corners, with the new one when the press made one
      base: Pixel[]; // their places on the screen at the press
      index: number; // the corner held
      grab: Pixel;
      keep: Pixel | null;
      now: Corner[] | null;
      nowAt: Pixel | null;
    } | null = null;
    const several = (e: MapMouseEvent | MapTouchEvent) => 'points' in e && e.points.length > 1;
    const onDown = (e: MapMouseEvent | MapTouchEvent) => {
      const before = ringRef.current;
      if (!before || several(e)) return; // two fingers zoom the map
      const corners = handles(before);
      const held = grabbed(
        corners.map((c) => map.project(c) as Pixel),
        e.point,
        GRAB_PX,
      );
      if (!held) return; // not on the line: the map pans as usual
      e.preventDefault(); // the map stays still while a corner is dragged
      say(null);
      const shape = [...corners];
      if (held.added) {
        const { lng, lat } = map.unproject([held.ring[held.index].x, held.ring[held.index].y]);
        shape.splice(held.index, 0, [lng, lat]);
      }
      pull = {
        before,
        shape,
        base: held.ring,
        index: held.index,
        grab: { x: e.point.x, y: e.point.y },
        keep: keep && map.project([keep.lon, keep.lat]),
        now: null,
        nowAt: null,
      };
    };
    const end = () => {
      if (!pull) return;
      const { before, now, nowAt, base, index } = pull;
      pull = null;
      if (!now || !nowAt) return; // a press with no drag changes nothing
      const places = base.map((p, i) => (i === index ? nowAt : p));
      const line = merged(now, places, index, MERGE_PX);
      setUndo((earlier) => [...earlier, before]);
      if (line !== now) setRing(line);
      ask(line);
    };
    const onMove = (e: MapMouseEvent | MapTouchEvent) => {
      if (!pull) return;
      if (several(e)) {
        // a second finger came down: the drag is dropped and the outline is as it was
        setRing(pull.before);
        pull = null;
        return;
      }
      if (e.originalEvent && 'buttons' in e.originalEvent && e.originalEvent.buttons === 0) {
        end(); // the button was let go somewhere the map did not see (over a panel, outside the window)
        return;
      }
      if (Math.hypot(e.point.x - pull.grab.x, e.point.y - pull.grab.y) < PULL_START_PX) return; // a press, not yet a drag
      const { base, index, shape } = pull;
      // the corner goes as far as the finger went: it does not jump to the finger
      const to = { x: base[index].x + e.point.x - pull.grab.x, y: base[index].y + e.point.y - pull.grab.y };
      const places = base.map((p, i) => (i === index ? to : p));
      if (pull.keep && !inside(places, pull.keep)) return; // this far would leave the tapped spot outside: the last good line stays
      const { lng, lat } = map.unproject([to.x, to.y]);
      // every other corner keeps its own place, to the last digit
      pull.now = shape.map((c, i) => (i === index ? ([lng, lat] as Corner) : c));
      pull.nowAt = to;
      setRing(pull.now);
    };
    // the view changed under a pull (a wheel or pinch zoom, a rotated phone): its screen places are stale, so the
    // pull is dropped and the outline is as it was
    const onView = () => {
      if (!pull) return;
      setRing(pull.before);
      pull = null;
    };
    map.on('movestart', onView);
    map.on('mousedown', onDown);
    map.on('touchstart', onDown);
    map.on('mousemove', onMove);
    map.on('touchmove', onMove);
    map.on('mouseup', end);
    map.on('touchend', end);
    // a release anywhere ends the pull, also over a panel or outside the map
    window.addEventListener('mouseup', end);
    window.addEventListener('touchend', end);
    window.addEventListener('touchcancel', end);
    window.addEventListener('blur', end);
    return () => {
      map.off('movestart', onView);
      map.off('mousedown', onDown);
      map.off('touchstart', onDown);
      map.off('mousemove', onMove);
      map.off('touchmove', onMove);
      map.off('mouseup', end);
      map.off('touchend', end);
      window.removeEventListener('mouseup', end);
      window.removeEventListener('touchend', end);
      window.removeEventListener('touchcancel', end);
      window.removeEventListener('blur', end);
    };
  }, [map, moving, keep, ask, say]);

  return { ring, area, canUndo: undo.length > 0, start, undoLast, drop };
}
