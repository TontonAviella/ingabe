import type { Map as MLMap } from 'maplibre-gl';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useSpotFigures } from '@/hooks/useSpotFigures';
import { mount, unmountAll } from '@/test/dom';

afterEach(unmountAll);

function Figures({ map, shown }: { map: MLMap; shown: boolean }) {
  useSpotFigures(map, shown);
  return null;
}

describe('the figures on the hexagons', () => {
  it('step aside while each field carries its own, and nothing else on the map does', async () => {
    const opacity: Record<string, number> = {};
    const ids = [
      'satellite-land-LgrowthAAAAA-r12',
      'satellite-land-reading-LgrowthAAAAA',
      'satellite-soil-reading-LsoilAAAAAAA-r10',
      'plots',
    ];
    const set = vi.fn((id: string, _: string, value: number) => {
      opacity[id] = value;
    });
    const map = {
      getStyle: () => ({ layers: ids.map((id) => ({ id })) }),
      getPaintProperty: (id: string) => opacity[id],
      setPaintProperty: set,
      isStyleLoaded: () => true,
      on: (_: string, again: () => void) => again(), // the change it makes tells it of a change: it must not answer forever
      off: vi.fn(),
    } as unknown as MLMap;
    mount(<Figures map={map} shown={false} />);
    await vi.waitFor(() => expect(Object.keys(opacity)).toHaveLength(2));
    expect(opacity).toEqual({ [ids[1]]: 0, [ids[2]]: 0 });
    expect(set).toHaveBeenCalledTimes(2);
  });
});
