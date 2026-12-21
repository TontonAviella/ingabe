import { describe, expect, it } from 'vitest';
import type { Corner } from '@/hooks/useFieldTaps';
import { cornerAdded, cornerDropped, cornerMoved, handLine, ringOf } from '@/lib/handLine';

const M = 1 / 111_320; // a metre near the equator, in degrees
/** A field of 100 by 100 m whose lower side bends by half a metre, point after point, as a hedge does. */
const bent: Corner[] = [
  ...Array.from({ length: 40 }, (_, i): Corner => [i * 2.5 * M, i === 0 ? 0 : 0.5 * Math.sin(i / 4) * M]),
  [100 * M, 0],
  [100 * M, 100 * M],
  [0, 100 * M],
];

// Murambi, 22 Dec 2026: a corner of Plot 13 was moved at one end, and the bend it shares with Field 1 at the other end
// became a straight side that cut into Field 1.
describe('a line moved by hand', () => {
  it('has a corner where the field turns, and keeps every point between', () => {
    const line = handLine(bent);
    expect(line.corners).toEqual([bent[0], [100 * M, 0], [100 * M, 100 * M], [0, 100 * M]]);
    expect(line.sides.map((side) => side.length)).toEqual([39, 0, 0, 0]);
    expect(ringOf(line)).toEqual(bent);
  });

  it('straightens the two sides of the corner that is moved, and no other', () => {
    const line = handLine(bent);
    const far: Corner = [105 * M, 105 * M];
    expect(ringOf(cornerMoved(line, 2, far))).toEqual([...bent.slice(0, 41), far, bent[42]]);
    const near: Corner = [-5 * M, -5 * M];
    expect(ringOf(cornerMoved(line, 0, near))).toEqual([near, ...bent.slice(40)]); // the bent side ends at this corner
    expect(ringOf(line)).toEqual(bent); // the line before is untouched: Undo goes back to it
  });

  it('takes a new corner on a side, and lets one go', () => {
    const line = handLine(bent);
    const middle: Corner = [100 * M, 50 * M];
    const more = cornerAdded(line, 2, middle);
    expect(more.corners).toHaveLength(5);
    expect(ringOf(more)).toEqual([...bent.slice(0, 41), middle, ...bent.slice(41)]);
    expect(ringOf(cornerDropped(more, 2))).toEqual(bent);
    expect(ringOf(cornerAdded(line, 1, middle)).slice(0, 3)).toEqual([bent[0], middle, [100 * M, 0]]); // the bent side
  });

  it('gives a line with few points each of them as a corner, and thins one with more than the server takes', () => {
    const few: Corner[] = [bent[0], [50 * M, 0.2 * M], [100 * M, 0], [100 * M, 100 * M]];
    expect(handLine(few).corners).toEqual(few);
    const many: Corner[] = Array.from({ length: 2000 }, (_, i) => {
      const turn = (i / 2000) * 2 * Math.PI;
      const wide = (500 + (i % 2)) * M;
      return [wide * Math.cos(turn), wide * Math.sin(turn)];
    });
    expect(ringOf(handLine(many)).length).toBeLessThanOrEqual(500);
  });
});
