// A line being moved by hand. Its corners are what a person drags. Between two corners it keeps the points it had: the
// bend of a hedge, the edge of the field beside it. Moving a corner makes the two sides that meet there straight and
// leaves every other side as it is; until 2026-12-22 it straightened them all.

import type { Corner } from '@/hooks/useFieldTaps';
import { fewCorners } from './cornerEdit';

export interface HandLine {
  corners: Corner[];
  /** sides[i]: the points between corner i and the one after it; none when that side is straight. */
  sides: Corner[][];
}

const MOST_HANDLES = 24; // an outline to drag by hand has no more corners than this
const CORNER_TOLERANCE_M = 1.0; // a point this close to a straight side is not a corner
const MOST_POINTS = 500; // the server takes 600 (field_taps.MAX_LINE_POINTS)
const POINT_TOLERANCE_M = 0.25; // what is left out of a line with more: less than a person sees

function few(ring: Corner[], tolerance: number, most: number): Corner[] {
  if (ring.length <= most) return ring;
  const east = 111_320 * Math.cos((ring[0][1] * Math.PI) / 180);
  const metres = ring.map((c, i) => ({ x: c[0] * east, y: c[1] * 110_540, i }));
  return fewCorners(metres, tolerance, most).map((m) => ring[m.i]);
}

/** An outline as a line to move: the model draws hundreds of small steps, a field has a handful of corners. An outline
 * with few points (one drawn by hand) has a corner at each of them. */
export function handLine(outline: Corner[]): HandLine {
  const ring = few(outline, POINT_TOLERANCE_M, MOST_POINTS);
  const corners = few(ring, CORNER_TOLERANCE_M, MOST_HANDLES);
  const at = new Set(corners);
  const from = ring.indexOf(corners[0]);
  const sides: Corner[][] = [];
  for (const point of [...ring.slice(from), ...ring.slice(0, from)]) {
    if (at.has(point)) sides.push([]);
    else sides[sides.length - 1].push(point);
  }
  return { corners, sides };
}

export function ringOf({ corners, sides }: HandLine): Corner[] {
  return corners.flatMap((corner, i) => [corner, ...sides[i]]);
}

/** Corner `index` at `to`, the two sides that meet there straight. */
export function cornerMoved({ corners, sides }: HandLine, index: number, to: Corner): HandLine {
  const before = (index + corners.length - 1) % corners.length;
  return {
    corners: corners.map((corner, i) => (i === index ? to : corner)),
    sides: sides.map((side, i) => (i === index || i === before ? [] : side)),
  };
}

/** A new corner at `at`, `index` its place among the corners: on the side after corner `index - 1`. */
export function cornerAdded({ corners, sides }: HandLine, index: number, at: Corner): HandLine {
  return {
    corners: [...corners.slice(0, index), at, ...corners.slice(index)],
    sides: [...sides.slice(0, index - 1), [], [], ...sides.slice(index)],
  };
}

/** The line without corner `index`: one straight side where two met. */
export function cornerDropped({ corners, sides }: HandLine, index: number): HandLine {
  const before = (index + corners.length - 1) % corners.length;
  return {
    corners: corners.filter((_, i) => i !== index),
    sides: sides.map((side, i) => (i === before ? [] : side)).filter((_, i) => i !== index),
  };
}
