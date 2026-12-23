import type { StyleSpecification } from 'maplibre-gl';

const KEY = 'ingabe.background';

/** The background this person chose, on this device. It was saved on the map itself until 2026-12-21: one person looking
 * at the street map changed it for everyone who opened the farm, and the map read as edited. */
export function chosenBackground(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null; // blocked storage: the map's own background shows
  }
}

export function keepBackground(name: string): void {
  try {
    localStorage.setItem(KEY, name);
  } catch {
    // private window or blocked storage: the choice lasts until the page is loaded again
  }
}

/** The sources a background brings; every other source on the map is the farm's or a tool's. */
export const BASEMAP_SOURCE_IDS = new Set([
  'openstreetmap',
  'esri-satellite',
  'esri-topo',
  // OpenFreeMap's street map:
  'ne2_shaded',
  'openmaptiles',
]);

/** The map as it is, on another background: all of the old background goes, the farm's layers stay on top. A street map
 * also has a plain colour under its roads, a layer without a source: left behind, it would cover the new background. */
export function onBackground(current: StyleSpecification, background: StyleSpecification, name: string): StyleSpecification {
  const ofFarm = current.layers.filter(
    (layer) =>
      layer.type !== 'background' && !('source' in layer && typeof layer.source === 'string' && BASEMAP_SOURCE_IDS.has(layer.source)),
  );
  const sourcesOfFarm = Object.entries(current.sources).filter(([id]) => !BASEMAP_SOURCE_IDS.has(id));
  return {
    ...current,
    sources: { ...background.sources, ...Object.fromEntries(sourcesOfFarm) },
    layers: [...background.layers, ...ofFarm],
    glyphs: background.glyphs || current.glyphs,
    sprite: background.sprite || current.sprite,
    metadata: { ...(current.metadata as Record<string, unknown> | undefined), current_basemap: name },
  };
}
