import { Evented, Event as MapEvent, type Map as MLMap } from 'maplibre-gl';
import { describe, expect, it, vi } from 'vitest';
import { followTheGround } from './followTheGround';

describe('the height of the ground under the map', () => {
  /** A map as MapLibre leaves it when a move the app made is over: still holding the height. */
  const movedByTheApp = (moving: boolean) => {
    const map = Object.assign(new Evented(), { _elevationFreeze: true, isMoving: () => moving, triggerRepaint: vi.fn() });
    followTheGround(map as unknown as MLMap);
    map.fire(new MapEvent('moveend'));
    return map;
  };

  it('is taken again after a move the app made', () => {
    const map = movedByTheApp(false);
    expect(map._elevationFreeze).toBe(false);
    expect(map.triggerRepaint).toHaveBeenCalledOnce();
  });

  it('is held while the next move is under way', () => {
    const map = movedByTheApp(true);
    expect(map._elevationFreeze).toBe(true);
    expect(map.triggerRepaint).not.toHaveBeenCalled();
  });
});

// The name is MapLibre's own and not promised: when a new version drops it, this says so before a map goes black.
it('MapLibre still holds the height under that name', async () => {
  const { Map: RealMap } = await import('maplibre-gl');
  expect(String((RealMap.prototype as unknown as { _prepareElevation: () => void })._prepareElevation)).toContain('_elevationFreeze');
});
