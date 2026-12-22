import type { Map as MLMap } from 'maplibre-gl';
import { useEffect, useRef } from 'react';

// 3D terrain on the project map: Rwanda's hills under the basemap and every layer (drone photos included),
// switched on and off in Layers. Elevation tiles come through our own server, which keeps each one after the
// first fetch (/api/basemaps/terrain).

const DEM_SRC = 'rw-terrain-dem';
const EXAGGERATION = 1.5; // Rwanda's hills read better slightly raised
const TILTED = 60;

/** Adds the elevation source and turns terrain on, if a style reload removed them. */
function applyTerrain(map: MLMap) {
  if (!map.getSource(DEM_SRC)) {
    map.addSource(DEM_SRC, {
      type: 'raster-dem',
      tiles: [`${window.location.origin}/api/basemaps/terrain/{z}/{x}/{y}.png`],
      tileSize: 256,
      maxzoom: 15,
      encoding: 'terrarium',
      attribution:
        'Terrain: <a href="https://registry.opendata.aws/terrain-tiles/" target="_blank" rel="noopener">Mapzen Terrain Tiles</a> (SRTM and others)',
    });
  }
  if (map.getTerrain()?.source !== DEM_SRC) map.setTerrain({ source: DEM_SRC, exaggeration: EXAGGERATION });
}

function removeTerrain(map: MLMap) {
  if (map.getTerrain()) map.setTerrain(null);
  if (map.getSource(DEM_SRC)) map.removeSource(DEM_SRC);
}

export function TerrainOverlay({ map, on: enabled }: { map: MLMap | null; on: boolean }) {
  // Tilt in when switched on, level out when switched off; not on first load, so a saved "on" keeps the user's view.
  const firstRun = useRef(true);
  useEffect(() => {
    if (!map) return;
    if (firstRun.current) {
      firstRun.current = false;
      return;
    }
    if (enabled && map.getPitch() < 30) map.easeTo({ pitch: TILTED, duration: 800 });
    if (!enabled && map.getPitch() > 0) map.easeTo({ pitch: 0, duration: 600 });
  }, [map, enabled]);

  // Terrain: set now and again after every style reload (Sage and the basemap switcher call setStyle).
  useEffect(() => {
    if (!map) return;
    if (!enabled) {
      try {
        removeTerrain(map);
      } catch {
        /* style mid-reload: nothing of ours is on it */
      }
      return;
    }
    const apply = () => {
      try {
        applyTerrain(map);
      } catch {
        map.once('idle', apply);
      }
    };
    apply();
    map.on('style.load', apply);
    return () => {
      map.off('style.load', apply);
      map.off('idle', apply);
    };
  }, [map, enabled]);

  return null;
}
