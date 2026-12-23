import type { Map as MLMap } from 'maplibre-gl';
import { useEffect } from 'react';

const FIGURES = /^satellite-.*-reading-/; // the layers of src/services/satellite_layers.py that write on the hexagons
const SEEN = 0.92;

/** The figure written on each hexagon of a map of the land. While Fields is open they step aside: every field carries its own
 * figure there, and two sets of numbers on one farm cannot be read. */
export function useSpotFigures(map: MLMap | null, shown: boolean) {
  useEffect(() => {
    if (!map) return;
    const opacity = shown ? SEEN : 0; // not their visibility: that says whether the whole map of the land is on
    const apply = () => {
      for (const { id } of map.getStyle()?.layers ?? []) {
        if (FIGURES.test(id) && map.getPaintProperty(id, 'text-opacity') !== opacity) map.setPaintProperty(id, 'text-opacity', opacity);
      }
    };
    if (map.isStyleLoaded()) apply();
    map.on('styledata', apply);
    return () => {
      map.off('styledata', apply);
    };
  }, [map, shown]);
}
