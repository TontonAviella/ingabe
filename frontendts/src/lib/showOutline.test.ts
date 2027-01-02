import type { Map as MLMap } from 'maplibre-gl';
import { expect, it, vi } from 'vitest';
import type { Box } from '@/lib/openingView';
import { bringIntoSight } from '@/lib/showOutline';

/** A screen of 400 by 800 that shows one degree in `pixels`, from the corner at 30, -2. */
function screen(pixels: number) {
  const fitBounds = vi.fn();
  const map = {
    project: ([lon, lat]: [number, number]) => ({ x: (lon - 30) * pixels, y: (-2 - lat) * pixels }),
    getContainer: () => ({ clientWidth: 400, clientHeight: 800 }),
    fitBounds,
  };
  return { map: map as unknown as MLMap, fitBounds };
}

it.each([
  ['stays where a person looks while the land is seen whole', 100, [31, -5, 32, -3], 0],
  ['goes to land that is only a speck on the screen', 10, [31, -5, 32, -3], 1],
  ['goes to land whose edge is off the screen', 100, [33, -5, 35, -3], 1],
  ['goes to land below the foot of the screen', 100, [31, -12, 32, -10], 1],
] as [string, number, Box, number][])('%s', (_, pixels, box, times) => {
  const { map, fitBounds } = screen(pixels);
  bringIntoSight(map, box);
  expect(fitBounds).toHaveBeenCalledTimes(times);
  if (times) expect(fitBounds.mock.calls[0][0]).toEqual(box);
});
