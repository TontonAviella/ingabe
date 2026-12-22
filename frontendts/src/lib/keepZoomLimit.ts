import type { Map as MLMap } from 'maplibre-gl';

/**
 * Makes `maxZoom` hold when the map is fitted to a box. On the globe, which our maps are, MapLibre (5.18) works the zoom
 * out again after applying it and forgets the limit: a map holding one photo opened half a metre wide, a green blur, where
 * every caller had asked for a field's width at most (2026-12-22). fitBounds goes through cameraForBounds, so all do.
 */
export function keepZoomLimit(map: Pick<MLMap, 'cameraForBounds'>): void {
  const fit = map.cameraForBounds.bind(map);
  map.cameraForBounds = (bounds, options) => {
    const camera = fit(bounds, options);
    const most = options?.maxZoom;
    return camera?.zoom !== undefined && most !== undefined && camera.zoom > most ? { ...camera, zoom: most } : camera;
  };
}
