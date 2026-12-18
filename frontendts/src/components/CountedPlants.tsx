import { useQuery } from '@tanstack/react-query';
import type { GeoJSONSource, Map as MLMap } from 'maplibre-gl';
import { useEffect, useMemo } from 'react';
import { getJson } from '@/lib/apiJson';
import type { MapLayer } from '@/lib/types';

// The plants of every count kept on the photo, one white ring each, drawn by the map itself from what the server
// keeps (src/routes/field_tap_routes.py get_counted_plants). Rings Sage drew lived only in the open page, so a
// reload, a restart or another question took them away; these stay. Roger, 18 Dec 2026: white rings.

interface CountedPlantsData extends GeoJSON.FeatureCollection {
  /** Plots of this photo are being counted now: more rings to come. */
  counting?: boolean;
}

const SOURCE = 'counted-plants';
const LAYER = 'counted-plants-rings';
const RING = '#FFFFFF';
const EMPTY: GeoJSON.FeatureCollection = { type: 'FeatureCollection', features: [] };
const LEGEND = {
  title: 'Plants seen in the photo',
  items: [{ label: "each ring is one plant seen; a field's count is in Fields", color: RING }],
};

export function useCountedPlants(layerId: string | null) {
  return useQuery<CountedPlantsData>({
    // under 'field-taps': whatever asks the fields again (a count from Sage, a field kept) asks for these too
    queryKey: ['field-taps', layerId, 'plants'],
    queryFn: () => getJson<CountedPlantsData>(`/api/layer/${layerId}/field-taps/plants`),
    enabled: !!layerId,
    staleTime: 60_000,
    retry: false, // a photo without fields (404, 409) has no rings: nothing to try again
    refetchInterval: (query) => (query.state.data?.counting ? 15_000 : false),
  });
}

export function CountedPlants({ map, layers, hiddenLayerIDs }: { map: MLMap | null; layers: MapLayer[]; hiddenLayerIDs: string[] }) {
  // the same photo the Fields panel works on: the first one shown
  const photo = useMemo(() => layers.find((l) => l.type === 'raster' && !hiddenLayerIDs.includes(l.id)) ?? null, [layers, hiddenLayerIDs]);
  const plants = useCountedPlants(photo?.id ?? null);
  const data = photo && plants.data ? plants.data : EMPTY;

  useEffect(() => {
    if (!map) return;
    const apply = () => {
      if (!map.getSource(SOURCE)) {
        map.addSource(SOURCE, { type: 'geojson', data: EMPTY });
        map.addLayer({
          id: LAYER,
          type: 'circle',
          source: SOURCE,
          metadata: { 'mundi:legend': LEGEND },
          // too small to tell one plant from the next below this: the rings would only grey the photo
          minzoom: 17,
          paint: {
            'circle-color': RING,
            'circle-opacity': 0,
            'circle-radius': ['interpolate', ['exponential', 2], ['zoom'], 17, 1.1, 18, 1.6, 20, 6, 22, 20],
            'circle-stroke-color': RING,
            'circle-stroke-width': ['interpolate', ['linear'], ['zoom'], 17, 0.8, 19, 1.5, 21, 2.5],
          },
        });
      }
      (map.getSource(SOURCE) as GeoJSONSource).setData(data);
      // no rings, no legend: a map without counts (or another industry's map) says nothing of plants
      map.setLayoutProperty(LAYER, 'visibility', data.features.length ? 'visible' : 'none');
    };
    if (map.isStyleLoaded()) apply();
    else map.once('idle', apply);
    map.on('style.load', apply); // a new style (basemap, a layer shown or hidden) wipes the map: draw them again
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
    };
  }, [map, data]);

  return null;
}
